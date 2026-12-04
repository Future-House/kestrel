"""Read-only artifact audit commands."""

from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError

from kestrel.installation import pi_extension
from kestrel.reports.trajectory_cli import trajectory_command
from kestrel.verification import Project, audit
from kestrel.verification.builtins import BUILTINS

app = typer.Typer(help="Verify selected scientific obligations against local artifacts.")


app.command("pi-extension")(pi_extension)
app.command("trajectory")(trajectory_command)


@app.command("audit")
def audit_command(
    project: Annotated[Path, typer.Argument(help="Verification project JSON.")],
    json_output: Annotated[
        bool, typer.Option("--json", help="Emit the full machine record.")
    ] = False,
    changed: Annotated[
        Path | None, typer.Option(help="Only check subjects that name this file.")
    ] = None,
) -> None:
    """Read project evidence and report what each check establishes."""
    try:
        spec = Project.model_validate_json(project.read_bytes())
        report = audit(spec, project.resolve().parent, BUILTINS, changed_path=changed)
    except ValidationError as exc:
        for error in exc.errors(include_input=False):
            location = ".".join(map(str, error["loc"])) or "project"
            typer.echo(f"{location}: {error['msg']}", err=True)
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
