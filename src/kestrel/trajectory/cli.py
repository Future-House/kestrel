"""Prepare, approve, run, and inspect local Raven evaluation plans."""

import json
import os
import time
from pathlib import Path
from typing import Annotated

import typer

from kestrel.envfile import load_kestrel_env
from kestrel.integrations.pi_session import read_pi_session
from kestrel.models.common import StrictModel, canonical_json
from kestrel.models.evidence import Digest
from kestrel.trajectory import raven
from kestrel.trajectory.atif import Projection, Question, digest_json, resolve_native, resolve_value
from kestrel.trajectory.evaluation import Evaluation
from kestrel.trajectory.export import ExportScope, export_kosmos, export_pi

app = typer.Typer(
    help="Review a saved trajectory and evaluate it with Raven.", no_args_is_help=True
)
JsonOption = Annotated[bool, typer.Option("--json", help="Emit stable JSON.")]


class Plan(StrictModel):
    question_versions: dict[str, int]
    scope: ExportScope | None = None


class Approval(raven.ExternalApproval):
    scope_sha256: Digest


def _emit(status: str, text: str, json_output: bool, **fields) -> None:
    result = {"schema_version": "kestrel.raven_cli/v1", "status": status, **fields}
    typer.echo(canonical_json(result) if json_output else text)


def _error(status: str, message: str, json_output: bool, **fields) -> None:
    _emit(status, message, json_output, message=message, **fields)
    raise typer.Exit(1)


def _write(path: Path, content: bytes) -> None:
    """Create a local-only file without clobbering a prior approval or attempt."""
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
        stream.write(content)


def _write_json(path: Path, content) -> None:
    _write(path, (canonical_json(content) + "\n").encode())


def _read_json(path: Path):
    return json.loads(path.read_bytes())


def _scope_digest(plan: Plan) -> str:
    return digest_json(plan.model_dump(mode="json"))


def _load_plan(directory: Path) -> tuple[Plan, Projection, list[Question], str, bool]:
    plan = Plan.model_validate(_read_json(directory / "scope.json"))
    body = (directory / "request.json").read_bytes()
    state, questions, digest, public_test = raven.load_request(body, plan.question_versions)
    projection = (
        plan.scope.projection(state)
        if plan.scope
        else Projection(state, {}, ("Only the submitted ATIF is available for evidence lookup.",))
    )
    return plan, projection, questions, digest, public_test


@app.command("export")
def export_command(
    source: Path,
    selection: Path,
    out: Path,
    kosmos: Annotated[bool, typer.Option(help="Read a saved Kosmos conversation capture.")] = False,
    json_output: JsonOption = False,
) -> None:
    """Export reviewed ATIF and a separate local source map."""
    try:
        exporter = export_kosmos if kosmos else export_pi
        state, scope = exporter(source.resolve(), _read_json(selection), selection.resolve().parent)
        out.mkdir(mode=0o700)
        _write_json(out / "atif.json", state)
        _write_json(out / "source-map.json", scope.model_dump(mode="json"))
    except (ValueError, OSError, KeyError, TypeError, AttributeError, StopIteration) as exc:
        _error("invalid_export", str(exc), json_output)
    _emit(
        "exported",
        f"ATIF and local evidence map saved in {out}.",
        json_output,
        atif=str(out / "atif.json"),
        source_map=str(out / "source-map.json"),
        session_id=scope.session_id,
        omitted_child_session_ids=scope.omitted_child_session_ids,
    )


@app.command()
def prepare(
    atif: Path,
    questions: Path,
    out: Path,
    source_map: Annotated[Path | None, typer.Option()] = None,
    public_test: Annotated[
        bool,
        typer.Option(
            help="Use Raven Free without a ZDR requirement for reviewed public or synthetic data."
        ),
    ] = False,
    json_output: JsonOption = False,
) -> None:
    """Create a local plan containing the exact outgoing JSON and review scope."""
    try:
        scope = ExportScope.model_validate(_read_json(source_map)) if source_map else None
        state = _read_json(atif)
        questions_list = [Question.model_validate(item) for item in _read_json(questions)]
        projection = scope.projection(state) if scope else Projection(state, {}, ())
        body, digest = raven.prepare_request(projection, questions_list, public_test=public_test)
        plan = Plan(question_versions={q.id: q.version for q in questions_list}, scope=scope)
        out.mkdir(mode=0o700)
        _write(out / "request.json", body)
        _write_json(out / "scope.json", plan.model_dump(mode="json"))
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        _error("invalid_input", str(exc), json_output)
    _emit(
        "prepared",
        f"Exact request saved in {out / 'request.json'}.",
        json_output,
        request_sha256=digest,
        scope_sha256=_scope_digest(plan),
        destination=raven.ENDPOINT,
        request_path=str(out / "request.json"),
        public_test=public_test,
    )


@app.command()
def preview(directory: Path, json_output: JsonOption = False) -> None:
    """Display the exact outgoing request and its separate local scope digest."""
    try:
        plan, projection, questions, digest, public_test = _load_plan(directory)
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        _error("invalid_plan", str(exc), json_output)
    body = raven.prepare_request(projection, questions, public_test=public_test)[0].decode()
    scope_digest = _scope_digest(plan)
    _emit(
        "preview",
        f"{raven.ENDPOINT}\nRequest {digest}\nScope {scope_digest}\n\n{body}",
        json_output,
        request_sha256=digest,
        scope_sha256=scope_digest,
        request_json=body,
        destination=raven.ENDPOINT,
        scope=plan.model_dump(mode="json"),
        public_test=public_test,
    )


@app.command()
def approve(
    directory: Path,
    request_sha256: Annotated[str, typer.Option()],
    scope_sha256: Annotated[str, typer.Option()],
    consent_ref: Annotated[str, typer.Option(help="Receipt for disclosure and possible charges.")],
    json_output: JsonOption = False,
) -> None:
    """Record a custodian's disclosure and spending approval for both reviewed digests."""
    try:
        plan, _, _, digest, _ = _load_plan(directory)
        if digest != request_sha256 or _scope_digest(plan) != scope_sha256:
            _error(
                "stale_approval",
                "The request or local scope differs from your review.",
                json_output,
            )
        approval = Approval(
            purpose="openrouter_raven",
            request_sha256=digest,
            scope_sha256=scope_sha256,
            consent_ref=consent_ref,
        )
        _write_json(directory / "approval.json", approval.model_dump(mode="json"))
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        _error("invalid_approval", str(exc), json_output)
    _emit("approved", f"Approval recorded for {digest}.", json_output, request_sha256=digest)


def _evaluation_status(result: Evaluation) -> str:
    if any(item.unresolved_citations for item in result.judgments):
        return "unresolved_citations"
    if all(item.status == "abstained" for item in result.judgments):
        return "provider_refusal"
    if any(item.status != "answered" for item in result.judgments):
        return "partial_response"
    if not any(item.supporting or item.contradictory for item in result.judgments):
        return "no_citations"
    return "evaluated"


@app.command()
def run(directory: Path, json_output: JsonOption = False) -> None:
    """Submit one approved request to OpenRouter and persist the outcome locally."""
    approval_file = directory / "approval.json"
    if not approval_file.is_file():
        _error("approval_required", "Review and approve this plan before submitting.", json_output)
    try:
        approval = Approval.model_validate(_read_json(approval_file))
        plan, projection, questions, digest, public_test = _load_plan(directory)
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        _error("stale_approval", "The approved plan could not be verified.", json_output)
    scope_digest = _scope_digest(plan)
    if digest != approval.request_sha256 or scope_digest != approval.scope_sha256:
        _error("stale_approval", "The request or local scope changed after approval.", json_output)
    attempt = directory / "attempt.json"
    if attempt.exists():
        _error(
            "attempt_exists", "This plan already has a recorded submission attempt.", json_output
        )
    try:
        load_kestrel_env()
    except (OSError, UnicodeError):
        _error(
            "environment_error",
            "The selected Kestrel environment file could not be read.",
            json_output,
        )
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not key:
        _error(
            "missing_credentials", "Set OPENROUTER_API_KEY or select its .env file.", json_output
        )
    try:
        _write_json(attempt, {"request_sha256": digest, "scope_sha256": scope_digest})
    except FileExistsError:
        _error(
            "attempt_exists", "This plan already has a recorded submission attempt.", json_output
        )
    except OSError:
        _error("write_failed", "The attempt could not be saved. No request was sent.", json_output)

    before = time.monotonic()
    try:
        result = raven.evaluate(
            projection,
            questions,
            api_key=key,
            approval=approval,
            public_test=public_test,
        )
    except raven.RavenError as exc:
        failure = {
            "status": "provider_failure",
            "request_sha256": digest,
            "scope_sha256": scope_digest,
            "message": str(exc),
            "http_status": exc.http_status,
            "provider_reason": exc.reason,
            "latency_seconds": time.monotonic() - before,
        }
        try:
            _write_json(directory / "failure.json", failure)
        except OSError:
            _error(
                "write_failed",
                "The provider failed and the failure receipt could not be saved.",
                json_output,
                **{k: v for k, v in failure.items() if k not in {"status", "message"}},
            )
        _error(
            "provider_failure",
            str(exc),
            json_output,
            request_sha256=digest,
            latency_seconds=failure["latency_seconds"],
            http_status=failure["http_status"],
            provider_reason=failure["provider_reason"],
        )
    try:
        _write_json(directory / "result.json", result.model_dump(mode="json"))
    except OSError:
        _error(
            "write_failed", "The provider answered but the result could not be saved.", json_output
        )
    status = _evaluation_status(result)
    _emit(
        status,
        f"Raven outcome: {status}. Saved {directory / 'result.json'}.",
        json_output,
        evaluation=result.model_dump(mode="json"),
    )
    if status in {"provider_refusal", "partial_response", "unresolved_citations"}:
        raise typer.Exit(1)


@app.command()
def inspect(directory: Path, json_output: JsonOption = False) -> None:
    """Verify result identity and open the original evidence for each citation."""
    try:
        plan, projection, questions, digest, _ = _load_plan(directory)
        attempt = _read_json(directory / "attempt.json")
        if attempt != {"request_sha256": digest, "scope_sha256": _scope_digest(plan)}:
            raise ValueError("attempt belongs to a different approved plan")
        result_file = directory / "result.json"
        if not result_file.is_file():
            failure_file = directory / "failure.json"
            if not failure_file.is_file():
                _error("outcome_unknown", "The attempt has no saved outcome.", json_output)
            failure = _read_json(failure_file)
            if any(failure.get(field) != value for field, value in attempt.items()):
                raise ValueError("failure receipt belongs to a different approved plan")
            _error(
                "provider_failure",
                failure["message"],
                json_output,
                request_sha256=digest,
                latency_seconds=failure["latency_seconds"],
                http_status=failure.get("http_status"),
                provider_reason=failure.get("provider_reason"),
            )
        result = Evaluation.model_validate(_read_json(result_file))
        if (
            result.request_sha256 != digest
            or result.input_sha256 != digest_json(projection.state)
            or [judgment.question for judgment in result.judgments] != questions
        ):
            raise ValueError("result belongs to a different approved plan")
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        _error("invalid_result", str(exc), json_output)

    evidence, lines = [], []
    unavailable = False
    native = None
    native_error = None
    if plan.scope and plan.scope.native_pi_session:
        native_path = Path(plan.scope.native_pi_session)
        try:
            if not native_path.is_file():
                raise ValueError("native Pi log is unavailable")
            native = read_pi_session(native_path)
        except (ValueError, OSError) as exc:
            native_error = str(exc)
    for judgment in result.judgments:
        identifier = judgment.question.id
        lines.append(f"{identifier}: {judgment.status} {judgment.value!r}")
        if not (judgment.supporting or judgment.contradictory):
            lines.append("  No resolved citations.")
        if judgment.unresolved_citations:
            lines.append(f"  Unresolved citations: {judgment.unresolved_citations}")
        for kind in ("supporting", "contradictory"):
            for saved in getattr(judgment, kind):
                item = {
                    "question_id": identifier,
                    "kind": kind,
                    "citation": saved.citation.model_dump(mode="json"),
                }
                try:
                    location = projection.locate(saved.citation)
                    if location.source:
                        value = location.source.resolve(projection.state, location.citation)
                        item.update(
                            status="resolved", source=location.source.model_dump(mode="json")
                        )
                    else:
                        value = resolve_value(projection.state, location.citation)
                        item.update(status="submitted_atif_only")
                    item.update(value=value)
                    if location.anchor:
                        item["anchor"] = location.anchor.model_dump(mode="json")
                        try:
                            if native is None:
                                raise ValueError(native_error or "native Pi log is unavailable")
                            if resolve_native(native, location) != value:
                                raise ValueError("native Pi text differs from approved evidence")
                            item["native_status"] = "resolved"
                        except (ValueError, OSError) as exc:
                            unavailable = True
                            item.update(native_status="unavailable", native_reason=str(exc))
                            lines.append(f"  Native Pi evidence unavailable: {exc}")
                    lines.append(f"  {item['status']} {saved.citation.path}: {value}")
                except (OSError, ValueError) as exc:
                    unavailable = True
                    item.update(status="unavailable", reason=str(exc))
                    lines.append(f"  Unavailable {saved.citation.path}: {exc}")
                evidence.append(item)
    status = "unavailable_evidence" if unavailable else _evaluation_status(result)
    _emit(
        status,
        "\n".join(lines),
        json_output,
        evidence=evidence,
        evaluation=result.model_dump(mode="json"),
    )
    if status in {
        "provider_refusal",
        "partial_response",
        "unresolved_citations",
        "unavailable_evidence",
    }:
        raise typer.Exit(1)
