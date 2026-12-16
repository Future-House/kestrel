"""Project startup, approval and Pi launch for scientific review."""

import hashlib
import json
import os
import subprocess
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal

import typer
from pydantic import Field

from kestrel.agent_session import AGENT_SESSION_ENV, refuse_in_agent_session
from kestrel.models.common import StrictModel
from kestrel.verification import Project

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


class Run(StrictModel):
    schema_version: Literal["kestrel.protocol_run/v1"] = "kestrel.protocol_run/v1"
    mode: Mode
    project_path: str
    project: Project | None
    protocol: ProtocolVersion | None
    approval: Approval | None
    started_at: datetime
    exit_code: int | None = None
    project_drift_at_exit: bool | None = None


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
        _, version = project_version(project)
        typer.echo(version.model_dump_json(indent=2))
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
        _, version = project_version(project)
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
        Path | None, typer.Option(help="External input path disclosed only to confirmation.")
    ] = None,
    print_mode: Annotated[
        bool, typer.Option("--print", help="Run a single live Pi turn without the interactive UI.")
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
            if version is None:
                raise ValueError(
                    "Missing project protocol. Draft and approve a protocol before confirming."
                )
            approved = check_approval(approval, project, version)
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
                "evidence roles and workspace paths, and acceptance criteria. Encode criteria in "
                "each obligation and choose a versioned verifier. Each requirement's "
                "applies_to value must match a subject kind, and each subject kind must "
                "have a requirement. Check that `kestrel run status` prints the draft digests "
                "before presenting it to the scientist for separate approval. "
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
            if version is not None:
                try:
                    receipt.project_drift_at_exit = project_version(project)[1] != version
                except (OSError, ValueError):
                    receipt.project_drift_at_exit = True
            temporary = out / "run.json.tmp"
            with temporary.open("x", encoding="utf-8") as stream:
                stream.write(receipt.model_dump_json(indent=2) + "\n")
            temporary.replace(receipt_path)
        if result.returncode:
            raise typer.Exit(result.returncode)
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc


@app.command("review")
def review(
    out: Annotated[Path, typer.Argument(help="New standalone private HTML file.")],
    run: Annotated[
        Path | None, typer.Option(help="Run receipt. Defaults to its sibling Pi trace.")
    ] = None,
    session: Annotated[
        list[Path] | None, typer.Option(help="Pi session files. Repeat for each worker.")
    ] = None,
    layout: Annotated[
        Path | None, typer.Option(help="Recorded stage, worker and handoff index JSON.")
    ] = None,
    label: Annotated[str | None, typer.Option(help="Label for the evidence source.")] = None,
) -> None:
    """Open protocol findings, recorded branches and underlying records in a browser."""
    from kestrel.reports.protocol_review import write_review

    try:
        write_review(out, run=run, sessions=session, layout=layout, label=label)
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc
