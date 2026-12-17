"""Read-only artifact audit commands."""

from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError

from kestrel.installation import discover_project, pi_extension
from kestrel.reports.trajectory_cli import trajectory_command
from kestrel.verification import Project, audit
from kestrel.verification.builtins import BUILTINS, project_registry
from kestrel.verification.first_check import app as first_check_app

app = typer.Typer(help="Verify selected scientific obligations against local artifacts.")


app.command("pi-extension")(pi_extension)
app.command("trajectory")(trajectory_command)
app.add_typer(first_check_app, name="first-check")


@app.command("audit")
def audit_command(
    project: Annotated[Path | None, typer.Argument(help="Verification project JSON.")] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Emit the full machine record.")
    ] = False,
    changed: Annotated[
        Path | None, typer.Option(help="Only check subjects that name this file.")
    ] = None,
    registry: Annotated[
        str | None, typer.Option(help="Explicitly import trusted verifier code: MODULE:ATTRIBUTE.")
    ] = None,
) -> None:
    """Read project evidence and report what each check establishes."""
    try:
        project = project or discover_project(Path.cwd())
        if project is None:
            raise ValueError("No kestrel.verify.json found; supply a project manifest.")
        spec = Project.model_validate_json(project.read_bytes())
        verifiers = project_registry(registry) if registry is not None else BUILTINS
        report = audit(spec, project.resolve().parent, verifiers, changed_path=changed)
    except ValidationError as exc:
        for error in exc.errors(include_input=False):
            location = ".".join(map(str, error["loc"])) or "project"
            typer.echo(f"{location}: {error['msg']}", err=True)
        raise typer.Exit(2) from exc
    except (AttributeError, ImportError) as exc:
        typer.echo("Audit could not import the requested verifier registry.", err=True)
        raise typer.Exit(2) from exc
    except (OSError, ValueError) as exc:
        typer.echo(f"Audit could not run: {exc}", err=True)
        raise typer.Exit(2) from exc
    if json_output:
        typer.echo(report.model_dump_json(indent=2))
        return
    typer.echo(f"{report.protocol_id} v{report.protocol_version}: {report.objective}")
    if not report.findings:
        typer.echo("No checks apply to the selected path.")
    for finding in report.findings:
        typer.echo(
            f"{finding.subject_id} / {finding.requirement.id}: {finding.status} — {finding.detail}"
        )
        if finding.next_action:
            typer.echo(f"  Next: {finding.next_action}")
        typer.echo(f"  Limit: {finding.limitation}")
    typer.echo(
        f"{len(report.findings)} findings in {report.elapsed_seconds:.3f} s. "
        "Only listed checks ran."
    )
