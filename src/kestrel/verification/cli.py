"""Read-only artifact audit commands."""

from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError

from kestrel.verification import Project, audit
from kestrel.verification.builtins import BUILTINS
from kestrel.verification.trajectory import read_pi_trajectory

app = typer.Typer(help="Verify selected scientific obligations against local artifacts.")


@app.command("pi-extension")
def pi_extension() -> None:
    """Print the bundled Pi extension path for explicit loading by Pi."""
    typer.echo(Path(__file__).with_name("pi.ts").resolve())


@app.command("trajectory")
def trajectory_command(
    session: Annotated[Path, typer.Argument(help="Local Pi v3 session JSONL.")],
    json_output: Annotated[
        bool, typer.Option("--json", help="Emit private linked observations.")
    ] = False,
    publication: Annotated[bool, typer.Option(help="Emit aggregate-only JSON for review.")] = False,
    budget_usd: Annotated[
        float | None, typer.Option(help="Advisory assistant USD threshold.")
    ] = None,
) -> None:
    """Summarize recorded work and resource use without exporting raw messages."""
    if json_output and publication:
        raise typer.BadParameter("choose either --json or --publication")
    try:
        trajectory = read_pi_trajectory(session, budget_usd=budget_usd)
    except (OSError, ValueError, OverflowError) as exc:
        typer.echo(f"Trajectory could not be read: {exc}", err=True)
        raise typer.Exit(2) from exc
    if publication or json_output:
        output = trajectory.publication if publication else trajectory
        typer.echo(output.model_dump_json(indent=2))
        return

    report = trajectory.publication
    summary = report.summary
    typer.echo(f"Pi v3 session: {report.complete_lines} complete lines across all saved branches.")
    if report.ignored_partial_tail:
        typer.echo("Ignored an unterminated final record; the file may contain more activity.")
    typer.echo(
        f"Assistant messages: {summary.assistant_messages}; "
        f"explicit token totals: {summary.messages_with_token_total}; "
        f"missing cost: {summary.assistant_messages_without_cost}."
    )
    totals = summary.assistant_tokens
    typer.echo(f"Assistant tokens: {_available(totals.total if totals else None)}.")
    typer.echo(
        f"Assistant cost subtotals in USD: "
        f"provider-reported {_available(summary.provider_reported_usd_subtotal)}, "
        f"catalog-estimated {_available(summary.catalog_estimated_usd_subtotal)}."
    )
    typer.echo(
        f"Excluded {summary.excluded_usage_records} non-assistant usage records. "
        f"Tool results: {summary.tool_results}; failures: {summary.tool_failures}; "
        f"unknown outcome: {summary.tool_results_without_outcome}."
    )
    typer.echo(
        f"Verification: {_available(summary.audit_seconds_sum)} summed audit seconds; "
        f"{_available(summary.probe_seconds_sum)} summed probe seconds "
        f"({summary.probe_timed_records} timed records, includes audit time)."
    )
    if summary.finding_counts:
        typer.echo("Findings: " + ", ".join(f"{k}={v}" for k, v in summary.finding_counts.items()))
    if budget_usd is not None:
        typer.echo(f"Advisory assistant USD threshold: {budget_usd:g}; {summary.budget_status}.")


def _available(value: float | int | None) -> str:
    return str(value) if value is not None else "unavailable"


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
