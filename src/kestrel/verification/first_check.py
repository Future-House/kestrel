"""Run one registered artifact check on files selected at the command line."""

import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError

from kestrel.verification import Evidence, Project, Status, _audit, _capture_file
from kestrel.verification.builtins import ASCII_ID_RULE, BUILTINS, EXACT_ID_RULE
from kestrel.verification.scientific import ReproductionMetric

app = typer.Typer(help="Run one check on local project files without a manifest.")

JsonOutput = Annotated[bool, typer.Option("--json", help="Emit the full machine record.")]
Capture = tuple[Evidence, bytes]


def _file(path: Path) -> Capture:
    return _capture_file(path, str(path))


def _json_evidence(value: object) -> Capture:
    data = json.dumps(value).encode("utf-8")
    return Evidence(path=None, state="read", sha256=hashlib.sha256(data).hexdigest()), data


def _adapt(convert: Callable[..., object], **files: Capture) -> Capture:
    for state in ("unavailable", "missing"):
        if any(evidence.state == state for evidence, _ in files.values()):
            return Evidence(path=None, state=state), b""
    try:
        return _json_evidence(convert(**{role: data for role, (_, data) in files.items()}))
    except ValueError as exc:
        return Evidence(path=None, state="unavailable", detail=str(exc)), b""


def _run(
    check: str,
    criterion: str,
    verifier: str,
    evidence: dict[str, Capture],
    json_output: bool,
    *,
    originals: dict[str, Capture] | None = None,
) -> None:
    project = Project.model_validate(
        {
            "schema_version": "kestrel.verification_project/v1",
            "objective": "Check one declared criterion on local research artifacts.",
            "protocol": {
                "id": "first-check",
                "version": 1,
                "requirements": [
                    {
                        "id": check,
                        "obligation": criterion,
                        "verifier": verifier,
                        "applies_to": "artifact",
                    }
                ],
            },
            "subjects": [
                {
                    "id": check,
                    "kind": "artifact",
                    "evidence": {role: role for role in evidence},
                }
            ],
        }
    )
    report = _audit(project, project.subjects, BUILTINS, evidence.__getitem__)
    (finding,) = report.findings
    if originals:
        finding.evidence.update({role: record for role, (record, _) in originals.items()})
    summaries = {
        Status.PASSED: ("PASSED", "Keep this result with the evidence and criterion."),
        Status.FAILED: (
            "FAILED (verified violation)",
            "Investigate the discrepancy and rerun.",
        ),
        Status.UNVERIFIED: (
            "UNVERIFIED",
            "Supply the missing or usable evidence and rerun.",
        ),
        Status.ERROR: (
            "ERROR (check could not assess)",
            "Correct the input or file access and rerun.",
        ),
    }
    summary, next_action = summaries[finding.status]
    if json_output:
        typer.echo(report.model_dump_json(indent=2))
    else:
        typer.echo(f"Criterion  {criterion}")
        typer.echo(f"Result     {summary}. {finding.detail}")
        for role, record in finding.evidence.items():
            origin = record.path or "prepared from arguments or supplied files"
            detail = f" ({record.detail})" if record.detail else ""
            typer.echo(f"Evidence   {role}  {origin}  [{record.state}]{detail}")
        typer.echo(f"Scope      {finding.limitation}")
        typer.echo(f"Next       {finding.next_action or next_action}")
    raise typer.Exit(
        {Status.PASSED: 0, Status.FAILED: 1, Status.ERROR: 2, Status.UNVERIFIED: 3}[finding.status]
    )


@app.command()
def metric(
    reported: Annotated[Path, typer.Argument(help="Reported metrics JSON.")],
    rerun: Annotated[Path, typer.Argument(help="Rerun metrics JSON.")],
    key: Annotated[str, typer.Option(help="Dotted JSON object key.")],
    tolerance: Annotated[
        str, typer.Option(help="Inclusive absolute tolerance in the metric's units.")
    ],
    json_output: JsonOutput = False,
) -> None:
    """Compare a reported value with a rerun."""
    fields = key.split(".")
    if any(not field.strip() for field in fields):
        raise typer.BadParameter("Use a nonempty dotted object key.", param_hint="--key")
    try:
        spec = ReproductionMetric(name=key, path=fields, absolute_tolerance=tolerance)
    except ValidationError as exc:
        raise typer.BadParameter(
            "Use a finite, nonnegative number.", param_hint="--tolerance"
        ) from exc
    original = _file(reported)
    _run(
        "metric",
        f"{key} agrees within an inclusive absolute tolerance of {spec.absolute_tolerance}.",
        "numeric_reproduction/v1",
        {
            "reported": original,
            "reproduced": original if rerun == reported else _file(rerun),
            "metrics": _json_evidence([spec.model_dump(mode="json")]),
        },
        json_output,
    )


def _split_json(**files: bytes) -> dict[str, list[str]]:
    splits = {}
    for role, data in files.items():
        rows = data.decode("utf-8").splitlines()
        if not rows or any(not row.strip() or row != row.strip() for row in rows):
            raise ValueError(f"{role} needs one nonblank ID per line, without surrounding spaces.")
        splits[role] = rows
    return splits


@app.command()
def split(
    development: Annotated[Path, typer.Argument(help="Development IDs, one per line.")],
    confirmation: Annotated[Path, typer.Argument(help="Confirmation IDs, one per line.")],
    normalize_ascii_hyphen_case: Annotated[
        bool,
        typer.Option(help="Apply the protocol's declared ASCII hyphen and case rule."),
    ] = False,
    json_output: JsonOutput = False,
) -> None:
    """Check whether development and confirmation IDs overlap."""
    rule = ASCII_ID_RULE if normalize_ascii_hyphen_case else EXACT_ID_RULE
    verifier = (
        "split_disjoint_ascii_hyphen_case/v1"
        if normalize_ascii_hyphen_case
        else "split_disjoint/v1"
    )
    first = _file(development)
    originals = {
        "development": first,
        "confirmation": first if confirmation == development else _file(confirmation),
    }
    _run(
        "split",
        f"Development and confirmation IDs have no overlap using {rule}.",
        verifier,
        {"splits": _adapt(_split_json, **originals)},
        json_output,
        originals=originals,
    )


def _excerpt_json(excerpt: bytes) -> dict[str, str]:
    quote = excerpt.decode("utf-8")
    quote = quote.removesuffix("\r\n") if quote.endswith("\r\n") else quote.removesuffix("\n")
    if not quote.strip():
        raise ValueError("The excerpt needs literal UTF-8 text.")
    return {"quote": quote}


@app.command()
def quote(
    excerpt: Annotated[Path, typer.Argument(help="UTF-8 file with the exact excerpt.")],
    source: Annotated[Path, typer.Argument(help="UTF-8 source text.")],
    json_output: JsonOutput = False,
) -> None:
    """Find a literal excerpt in supplied source text."""
    original = _file(excerpt)
    _run(
        "quote",
        "The literal excerpt occurs in the supplied source text.",
        "exact_quote/v1",
        {
            "citation": _adapt(_excerpt_json, excerpt=original),
            "source": original if source == excerpt else _file(source),
        },
        json_output,
        originals={"excerpt": original},
    )


@app.command()
def identity(
    delivered: Annotated[Path, typer.Argument(help="Received file.")],
    expected: Annotated[str, typer.Option(help="SHA-256 saved for the intended version.")],
    json_output: JsonOutput = False,
) -> None:
    """Compare a received file with a previously saved SHA-256."""
    digest = expected.lower().removeprefix("sha256:")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise typer.BadParameter("Supply a full SHA-256 digest.", param_hint="--expected")
    _run(
        "identity",
        f"The received file matches the saved SHA-256 {digest}.",
        "artifact_identity/v1",
        {
            "identity": _json_evidence(
                {"uri": "urn:kestrel:expected-artifact", "sha256": f"sha256:{digest}"}
            ),
            "artifact": _file(delivered),
        },
        json_output,
    )
