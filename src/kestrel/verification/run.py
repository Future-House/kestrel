"""Project startup, approval and Pi launch for scientific review."""

import hashlib
import json
import os
import subprocess
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal

import typer
from pydantic import Field, model_validator

from kestrel.agent_session import AGENT_SESSION_ENV, refuse_in_agent_session
from kestrel.models.common import StrictModel
from kestrel.verification import (
    Amendment,
    AssessmentState,
    Audit,
    Disposition,
    Project,
    Status,
    Verdict,
    _capture,
    audit,
)
from kestrel.verification.builtins import BUILTINS
from kestrel.verification.scoped_gate import ScopedDecision, decide

app = typer.Typer(help="Start and review protocol-scoped Pi runs.", no_args_is_help=True)
Manifest = Annotated[Path, typer.Option(help="Project manifest, at the root of the Pi workspace.")]
DEFAULT_PROJECT = Path("kestrel.verify.json")


class Mode(StrEnum):
    EXPLORE = "explore"
    DRAFT = "draft"
    CONFIRM = "confirm"


class ProtocolVersion(StrictModel):
    id: str
    version: int
    protocol_sha256: str
    project_sha256: str


class Approval(StrictModel):
    schema_version: Literal["kestrel.project_approval/v1"] = "kestrel.project_approval/v1"
    project_path: str
    protocol: ProtocolVersion
    approved_by: str = Field(min_length=1)
    approved_at: datetime


class ConfirmationChecks(StrictModel):
    status: Literal["complete", "incomplete"]
    detail: str | None = None
    audit: Audit | None = None
    assessment: AssessmentState | None = None


class Run(StrictModel):
    schema_version: Literal["kestrel.protocol_run/v1"] = "kestrel.protocol_run/v1"
    mode: Mode
    project_path: str
    project: Project | None
    protocol: ProtocolVersion | None
    approval: Approval | None
    started_at: datetime
    ended_at: datetime | None = None
    exit_code: int | None = None
    project_drift_at_exit: bool | None = None
    confirmation_checks: ConfirmationChecks | None = None


class Entry(StrictModel):
    session_id: str
    observation_id: str


class Check(Entry):
    finding_index: int = Field(ge=0)


class CompletionCheck(StrictModel):
    source: Literal["completion"] = "completion"
    finding_index: int = Field(ge=0)


class SubmissionReceipt(StrictModel):
    schema_version: Literal["kestrel.submission_receipt/v1"] = "kestrel.submission_receipt/v1"
    artifact: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    check: Check | CompletionCheck
    check_record_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    run_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    protocol_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    recorded_at: datetime
    scoped_decision: ScopedDecision | None = None

    @model_validator(mode="after")
    def validate_check_record(self):
        if isinstance(self.check, Check) != (self.check_record_sha256 is not None):
            raise ValueError("A Pi check requires its record fingerprint.")
        decision = self.scoped_decision
        if decision is not None:
            if decision.artifact_sha256 != "sha256:" + self.sha256:
                raise ValueError("Scoped decision does not identify the delivered artifact.")
            if decision.disposition == "accepted" and (
                decision.request is None
                or decision.assessment is None
                or decision.assessment.status != "supported"
            ):
                raise ValueError("An accepted submission requires a bound support assessment.")
        return self


def artifact_path(name: str) -> PurePosixPath | None:
    path = PurePosixPath(name)
    return path if path.parts and not path.is_absolute() and ".." not in path.parts else None


def checked_artifact_digest(audit: Audit, finding_index: int, path: PurePosixPath) -> str | None:
    digests = {
        ev.sha256
        for ev in audit.findings[finding_index].evidence.values()
        if ev.path and artifact_path(ev.path) == path and ev.state == "read" and ev.sha256
    }
    return next(iter(digests)) if len(digests) == 1 else None


def completion_audit(run: Run | None) -> Audit | None:
    if run and run.mode == Mode.CONFIRM and run.ended_at and run.confirmation_checks:
        return run.confirmation_checks.audit
    return None


def project_version(path: Path) -> tuple[Project, ProtocolVersion]:
    if path.is_symlink():
        raise ValueError("The project manifest must be a regular workspace file.")
    data = path.read_bytes()
    project = Project.model_validate_json(data)
    return project, ProtocolVersion(
        id=project.protocol.id,
        version=project.protocol.version,
        protocol_sha256=project.protocol.digest(),
        project_sha256=hashlib.sha256(data).hexdigest(),
    )


def check_confirmation_plan(project: Project) -> None:
    """Require explicit deliverables and a runnable required check for each."""
    if not project.outputs:
        raise ValueError("Confirmation requires a nonempty outputs list in the project manifest.")
    outputs = [artifact_path(name) for name in project.outputs]
    if None in outputs or len(set(outputs)) != len(outputs):
        raise ValueError("Confirmation outputs must be unique workspace-relative file paths.")

    covered = set()
    for requirement in project.protocol.requirements:
        verifier = BUILTINS.get(requirement.verifier)
        if verifier is None:
            raise ValueError(f"Unknown run verifier: {requirement.verifier}.")
        for subject in project.subjects:
            if subject.kind != requirement.applies_to:
                continue
            for role in verifier.roles:
                name = subject.evidence.get(role)
                path = artifact_path(name) if name else None
                if path is None:
                    raise ValueError(
                        f"{subject.id} / {requirement.id} needs a workspace-relative "
                        f"evidence path for {role}."
                    )
                if requirement.level == "required":
                    covered.add(path)

    uncovered = [str(path) for path in outputs if path not in covered]
    if uncovered:
        raise ValueError("Outputs without a required check: " + ", ".join(uncovered) + ".")


def finish_confirmation(receipt: Run, manifest: Path) -> ConfirmationChecks:
    if receipt.exit_code != 0:
        return ConfirmationChecks(
            status="incomplete",
            assessment=AssessmentState.TECHNICAL_ERROR
            if receipt.exit_code
            else AssessmentState.OUTSTANDING,
            detail="Pi did not complete successfully.",
        )
    if receipt.project_drift_at_exit:
        return ConfirmationChecks(
            status="incomplete",
            assessment=AssessmentState.OUTSTANDING,
            detail="The approved project changed.",
        )
    assert receipt.project is not None
    try:
        report = audit(receipt.project, manifest.parent, BUILTINS)
    except (OSError, ValueError):
        return ConfirmationChecks(
            status="incomplete",
            assessment=AssessmentState.TECHNICAL_ERROR,
            detail="The completion audit could not run.",
        )
    return confirmation_checks(report)


def confirmation_checks(report: Audit) -> ConfirmationChecks:
    blocked = any(
        not item.settles_requirement
        for item in report.findings
        if item.requirement.level == "required"
    )
    return ConfirmationChecks(status="incomplete" if blocked else "complete", audit=report)


def external_path(path: Path, project: Path) -> Path:
    resolved = path.resolve()
    if resolved.is_relative_to(project.parent):
        raise ValueError(f"{path} must be outside the Pi workspace {project.parent}")
    return resolved


def check_approval(path: Path | None, project: Path, version: ProtocolVersion) -> Approval:
    if path is None:
        raise ValueError(
            "Missing approval. Review the project and record approval before confirming."
        )
    path = external_path(path, project)
    if not path.is_file():
        raise ValueError(
            "Missing approval. Review the project and record approval before confirming."
        )
    approval = Approval.model_validate_json(path.read_bytes())
    if approval.project_path != str(project) or approval.protocol != version:
        raise ValueError(
            "Protocol drift or project mismatch. Review and approve the current project."
        )
    return approval


@app.command("status")
def status(
    project: Manifest = DEFAULT_PROJECT,
    approval: Annotated[
        Path | None, typer.Option(help="External scientist approval record.")
    ] = None,
) -> None:
    """Inspect the current protocol and available startup modes."""
    project = project.parent.resolve() / project.name
    try:
        plan, version = project_version(project)
        typer.echo(version.model_dump_json(indent=2))
        check_confirmation_plan(plan)
        check_approval(approval, project, version)
        typer.echo("Confirmation available with recorded operator approval.")
    except (OSError, ValueError) as exc:
        typer.echo(f"Confirmation unavailable. {exc}")
    typer.echo("Exploration and protocol drafting are available.")


@app.command("approve")
def approve(
    approval: Annotated[Path, typer.Argument(help="New approval file outside the workspace.")],
    reviewed_digest: Annotated[str, typer.Option(help="Reviewed project_sha256 from run status.")],
    by: Annotated[str, typer.Option(help="Scientist recording the approval.")],
    project: Manifest = DEFAULT_PROJECT,
) -> None:
    """Record the scientist's approval of the exact reviewed manifest."""
    try:
        refuse_in_agent_session("run approve")
        project = project.parent.resolve() / project.name
        approval = external_path(approval, project)
        plan, version = project_version(project)
        check_confirmation_plan(plan)
        if version.project_sha256 != reviewed_digest or not by.strip():
            raise ValueError("Approval requires the reviewed project digest and scientist name.")
        record = Approval(
            project_path=str(project),
            protocol=version,
            approved_by=by.strip(),
            approved_at=datetime.now(UTC),
        )
        with NamedTemporaryFile(mode="w", dir=approval.parent, encoding="utf-8") as stream:
            stream.write(record.model_dump_json(indent=2) + "\n")
            stream.flush()
            os.link(stream.name, approval)
        typer.echo(f"Approval recorded for {version.protocol_sha256} at {approval}.")
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc


@app.command("start")
def start(
    out: Annotated[Path, typer.Argument(help="New run directory outside the workspace.")],
    prompt: Annotated[str, typer.Option(help="Research task to give Pi.")],
    mode: Annotated[
        Mode, typer.Option(help="Explore, draft a protocol, or confirm.")
    ] = Mode.EXPLORE,
    project: Manifest = DEFAULT_PROJECT,
    approval: Annotated[
        Path | None, typer.Option(help="External scientist approval record.")
    ] = None,
    held_out: Annotated[
        Path | None,
        typer.Option(help="External input path disclosed only to confirmation."),
    ] = None,
    print_mode: Annotated[
        bool,
        typer.Option("--print", help="Run a single live Pi turn without the interactive UI."),
    ] = False,
) -> None:
    """Launch Pi with the project audit hook and save a run receipt."""
    try:
        # Anchor to the manifest's directory, even when no draft exists.
        project = project.parent.resolve() / project.name
        out = external_path(out, project)
        spec, version = None, None
        if project.is_file() and mode != "draft":
            try:
                spec, version = project_version(project)
            except (OSError, ValueError):
                if mode == "confirm":
                    raise
                typer.echo(
                    "Project could not be read. Starting exploration without a protocol snapshot.",
                    err=True,
                )
        approved = None
        if mode == "confirm":
            if version is None or spec is None:
                raise ValueError(
                    "Missing project protocol. Draft and approve a protocol before confirming."
                )
            check_confirmation_plan(spec)
            approved = check_approval(approval, project, version)
            prompt += "\n\nApproved scientific outputs: " + json.dumps(spec.outputs)
        if held_out is not None:
            if mode != "confirm":
                raise ValueError("Held-out inputs require confirmation mode.")
            held_out = external_path(held_out, project)
            if not held_out.exists():
                raise ValueError("The held-out input does not exist.")
        if mode == "draft":
            prompt = (
                f"Work with the scientist to draft {project.name} using the "
                "kestrel.verification_project/v1 schema. Propose an objective, requirements, "
                "an outputs list, evidence roles and workspace paths, and acceptance criteria. "
                "Encode criteria in "
                "each obligation and choose a versioned verifier. Each requirement's "
                "applies_to value must match a subject kind, and each subject kind must "
                "have a requirement. Each output needs a required check with a registered "
                "verifier. "
                "Check `kestrel run status` "
                "for readiness before presenting it to the scientist for separate approval. "
                "The manifest schema is "
                + json.dumps(Project.model_json_schema())
                + "\n\n"
                + prompt
            )
        if held_out is not None:
            prompt += f"\n\nApproved confirmation input path: {held_out}"
        env = {**os.environ, AGENT_SESSION_ENV: "1", "KESTREL_ADVISORY": "0"}
        extension = Path(__file__).with_name("pi.ts").resolve()
        command = [
            "pi",
            "-e",
            str(extension),
            "--session",
            str(out / "pi.jsonl"),
            "--kestrel-project",
            project.name,
            "--kestrel-live-audit",
        ]
        if print_mode:
            command.append("--print")
        if mode == "confirm" and project_version(project)[1] != version:
            raise ValueError("Protocol drift detected immediately before launch.")
        out.mkdir(mode=0o700)
        receipt = Run(
            mode=mode,
            project_path=str(project),
            project=spec,
            protocol=version,
            approval=approved,
            started_at=datetime.now(UTC),
        )
        receipt_path = out / "run.json"
        receipt_path.write_text(receipt.model_dump_json(indent=2) + "\n", encoding="utf-8")
        try:
            result = subprocess.run(
                [*command, "--", prompt], cwd=project.parent, env=env, check=False
            )
        except OSError:
            receipt.exit_code = 127
            raise
        else:
            receipt.exit_code = result.returncode
        finally:
            receipt.ended_at = datetime.now(UTC)
            if version is not None:
                try:
                    receipt.project_drift_at_exit = project_version(project)[1] != version
                except (OSError, ValueError):
                    receipt.project_drift_at_exit = True
            if mode == Mode.CONFIRM:
                receipt.confirmation_checks = finish_confirmation(receipt, project)
            temporary = out / "run.json.tmp"
            with temporary.open("x", encoding="utf-8") as stream:
                stream.write(receipt.model_dump_json(indent=2) + "\n")
            temporary.replace(receipt_path)
        if result.returncode:
            raise typer.Exit(result.returncode)
        if receipt.confirmation_checks and receipt.confirmation_checks.status == "incomplete":
            typer.echo(
                "Confirmation incomplete. See the required check results in the run receipt.",
                err=True,
            )
            raise typer.Exit(1)
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc


@app.command("disposition")
def disposition(
    out: Annotated[Path, typer.Argument(help="New receipt outside the Pi workspace.")],
    run: Annotated[
        Path, typer.Option(help="Retained confirmation receipt reviewed by the scientist.")
    ],
    reviewed_digest: Annotated[str, typer.Option(help="SHA-256 of the exact reviewed receipt.")],
    finding: Annotated[int, typer.Option(min=0, help="Zero-based completion finding index.")],
    by: Annotated[str, typer.Option(help="Scientist recording the decision.")],
    decision: Annotated[str, typer.Option(help="pending, accepted, or rejected.")],
    impact: Annotated[str, typer.Option(help="Scientific impact of the deviation.")],
    rationale: Annotated[str, typer.Option(help="Reason for the decision.")],
    amendment_version: Annotated[int | None, typer.Option(help="Later protocol version.")] = None,
    amendment_change: Annotated[
        str | None, typer.Option(help="What changed in that version.")
    ] = None,
) -> None:
    """Record a scientific decision in a new receipt, retaining the original finding."""
    try:
        refuse_in_agent_session("run disposition")
        run_bytes = run.read_bytes()
        digest = hashlib.sha256(run_bytes).hexdigest()
        if digest != reviewed_digest:
            raise ValueError("The reviewed digest does not identify the supplied receipt.")
        receipt = Run.model_validate_json(run_bytes)
        report = completion_audit(receipt)
        if (
            report is None
            or receipt.exit_code != 0
            or receipt.project_drift_at_exit is not False
            or not receipt.protocol
            or not receipt.approval
            or receipt.approval.protocol != receipt.protocol
            or receipt.approval.project_path != receipt.project_path
            or (report.protocol_id, report.protocol_version, report.protocol_sha256)
            != (receipt.protocol.id, receipt.protocol.version, receipt.protocol.protocol_sha256)
        ):
            raise ValueError("A disposition requires a completed audit of the approved protocol.")
        if finding >= len(report.findings):
            raise ValueError("The completion finding is unavailable.")
        item = report.findings[finding]
        if item.outcome is None or item.outcome.verdict != Verdict.VIOLATES:
            raise ValueError("A disposition requires a recorded protocol violation.")
        if (amendment_version is None) != (amendment_change is None):
            raise ValueError("Supply both the amendment version and change description.")
        item.disposition = Disposition(
            decision=decision,
            reviewer=by,
            impact=impact,
            rationale=rationale,
            decided_at=datetime.now(UTC),
            source_run_sha256=digest,
            amendment=(
                Amendment(version=amendment_version, change=amendment_change)
                if amendment_version is not None and amendment_change is not None
                else None
            ),
        )
        # Validate the amended receipt without writing to, or rerunning, the source.
        report = Audit.model_validate(report.model_dump())
        receipt.confirmation_checks = confirmation_checks(report)
        out = external_path(out, Path(receipt.project_path))
        _write_new_receipt(out, receipt.model_dump_json(indent=2))
        typer.echo(
            f"Disposition recorded. Workspace confirmation {receipt.confirmation_checks.status}."
        )
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc


def _current_project(path: Path, receipt: Run) -> bool:
    try:
        current, version = project_version(path)
    except (OSError, ValueError):
        return False
    return current == receipt.project and version == receipt.protocol


def _write_new_receipt(out: Path, contents: str) -> None:
    with NamedTemporaryFile(mode="w", dir=out.parent, encoding="utf-8") as stream:
        stream.write(contents + "\n")
        stream.flush()
        os.link(stream.name, out)


@app.command("submit")
def submit(
    out: Annotated[Path, typer.Argument(help="New receipt file outside the Pi workspace.")],
    run: Annotated[Path, typer.Option(help="Completed run receipt.")],
    artifact: Annotated[str, typer.Option(help="Artifact's workspace-relative path in the audit.")],
    delivered: Annotated[
        Path, typer.Option(help="Harness-controlled copy of the delivered bytes.")
    ],
    finding: Annotated[
        int, typer.Option(min=0, help="Zero-based index of the designated finding.")
    ],
    check: Annotated[
        str | None, typer.Option(help="Pi observation ID of the designated Kestrel audit.")
    ] = None,
    completion: Annotated[
        str | None, typer.Option(help="SHA-256 of the run receipt containing the completion audit.")
    ] = None,
) -> None:
    """Record delivered bytes and apply any approved scoped acceptance check."""
    from kestrel.integrations.pi_session import read_pi_session

    try:
        refuse_in_agent_session("run submit")
        if (check is None) == (completion is None):
            raise ValueError("Designate exactly one of --check or --completion.")
        run_bytes = run.read_bytes()
        run_sha256 = hashlib.sha256(run_bytes).hexdigest()
        receipt = Run.model_validate_json(run_bytes)
        if not receipt.ended_at or not receipt.protocol:
            raise ValueError("Submission requires a completed run with a recorded protocol.")
        project = Path(receipt.project_path)
        out = external_path(out, project)
        delivered = external_path(delivered, project)
        path = artifact_path(artifact)
        if path is None or not delivered.is_file():
            raise ValueError("Supply an artifact path and a regular delivered file.")
        record_sha256 = None
        if completion is not None:
            if completion != run_sha256:
                raise ValueError(
                    "The completion digest does not identify the supplied run receipt."
                )
            audit = completion_audit(receipt)
            designation = CompletionCheck(finding_index=finding)
        else:
            session = read_pi_session(run.with_name("pi.jsonl"))
            obs = next((obs for obs in session.observations if obs.id == check), None)
            if obs is None:
                raise ValueError("The designated check is unavailable in the run's Pi trace.")
            audit = obs.audit
            record_sha256 = obs.record.sha256
            designation = Check(
                session_id=session.session_id, observation_id=obs.id, finding_index=finding
            )
        if audit is None or finding >= len(audit.findings):
            raise ValueError("The designated finding is unavailable.")
        if audit.protocol_sha256 != receipt.protocol.protocol_sha256:
            raise ValueError("The designated check used a different protocol.")
        checked_digest = checked_artifact_digest(audit, finding, path)
        if checked_digest is None:
            raise ValueError("The designated check must capture one version of the artifact.")

        config = receipt.project.scoped_handoff if receipt.project else None
        scoped = config is not None and path.as_posix() == config.artifact
        if scoped and out.exists():
            raise ValueError("Submission receipt already exists. Select a new receipt for a retry.")
        with delivered.open("rb") as stream:
            before = os.fstat(stream.fileno())
            if scoped:
                raw = stream.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024:
                    raise ValueError("Scoped proposal exceeds one MiB.")
                digest = hashlib.sha256(raw).hexdigest()
            else:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            after = os.fstat(stream.fileno())
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ):
            raise ValueError("Delivered file changed while its fingerprint was being captured.")
        decision = None
        if scoped:
            assert config is not None
            failure = None
            completion_report = completion_audit(receipt)
            if (
                receipt.mode != Mode.CONFIRM or receipt.exit_code != 0
                or receipt.approval is None or receipt.approval.protocol != receipt.protocol
                or receipt.project_drift_at_exit
                or completion_report is None
                or completion_report.protocol_sha256 != receipt.protocol.protocol_sha256
                or any(row.status != Status.PASSED for row in completion_report.findings
                       if row.requirement.level == "required")
                or audit.findings[finding].status != Status.PASSED
            ):
                failure = "The approved confirmation and designated required checks must pass."
            elif digest != checked_digest:
                failure = "Delivered artifact differs from the version captured by the check."
            elif not _current_project(project, receipt):
                failure = "The approved project or evidence selection changed since confirmation."
            decision = decide(
                config, project.parent, raw, receipt.protocol.project_sha256,
                prerequisite_failure=failure,
            )
            if decision.disposition == "accepted":
                # Recheck the mutable delivery and project before publishing the decision.
                current, _ = _capture(delivered.parent, delivered.name)
                changed = current.sha256 != digest or not _current_project(project, receipt)
                for item in config.evidence:
                    source, _ = _capture(project.parent.resolve(), item.source.uri)
                    changed |= source.sha256 != item.source.sha256[7:]
                if changed:
                    decision = decision.model_copy(update={
                        "disposition": "failed",
                        "reason": "The delivery, project, or evidence changed during assessment.",
                    })
        submission = SubmissionReceipt(
            artifact=str(path),
            sha256=digest,
            check=designation,
            check_record_sha256=record_sha256,
            run_sha256=run_sha256,
            protocol_sha256=receipt.protocol.protocol_sha256,
            recorded_at=datetime.now(UTC),
            scoped_decision=decision,
        )
        contents = (
            submission.model_dump_json(indent=2, exclude_none=True)
            if decision is None
            else submission.model_dump_json(indent=2)
        )
        _write_new_receipt(out, contents)
        if decision is not None:
            typer.echo(f"Submission {decision.disposition.replace('_', ' ')} at {out}.")
            if decision.disposition != "accepted":
                typer.echo(decision.reason, err=True)
                raise typer.Exit(1)
        else:
            typer.echo(f"Submission receipt recorded for {path} at {out}.")
        if digest != checked_digest:
            typer.echo("Submitted version differs from checked version.", err=True)
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc


@app.command("review")
def review(
    out: Annotated[Path, typer.Argument(help="New standalone private HTML file.")],
    run: Annotated[
        Path | None, typer.Option(help="Run receipt. Defaults to its sibling Pi trace.")
    ] = None,
    session: Annotated[
        list[Path] | None,
        typer.Option(help="Pi session files. Repeat for each worker."),
    ] = None,
    layout: Annotated[
        Path | None, typer.Option(help="Recorded stage, worker and handoff index JSON.")
    ] = None,
    claude_session: Annotated[
        list[Path] | None,
        typer.Option(help="Claude Code transcripts. Repeat for each tree in the dashboard."),
    ] = None,
    codex_session: Annotated[
        list[Path] | None, typer.Option(help="Codex rollout files. Repeat for each session.")
    ] = None,
    antigravity_session: Annotated[
        list[Path] | None,
        typer.Option(help="Antigravity CLI transcripts, each in its native UUID directory."),
    ] = None,
    label: Annotated[str | None, typer.Option(help="Label for the evidence source.")] = None,
    follow_up: Annotated[
        list[Path] | None,
        typer.Option(help="Audit JSON to show separately from in-run checks. Repeat as needed."),
    ] = None,
    submission: Annotated[
        list[Path] | None,
        typer.Option(help="Harness submission receipts. Repeat for each check."),
    ] = None,
    stage_run: Annotated[
        list[Path] | None, typer.Option(help="Pipeline stage receipts with saved handoff checks.")
    ] = None,
    coverage: Annotated[
        Path | None,
        typer.Option(help="Review coverage JSON downloaded from an earlier review page."),
    ] = None,
) -> None:
    """Open protocol findings, recorded branches and underlying records in a browser."""
    from kestrel.reports.protocol_review import write_review

    try:
        write_review(
            out,
            run=run,
            sessions=session,
            claude_sessions=claude_session,
            codex_sessions=codex_session,
            antigravity_sessions=antigravity_session,
            layout=layout,
            label=label,
            submissions=submission,
            follow_ups=follow_up,
            stage_runs=stage_run,
            coverage=coverage,
        )
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc
