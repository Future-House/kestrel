"""Resource reports from saved agent observations."""

import json
from pathlib import Path
from typing import Annotated

import typer

from kestrel.integrations.session_inputs import (
    ClaudeInput,
    CodexInput,
    GeminiInput,
    OpenCodeInput,
    read_saved_sessions,
)
from kestrel.models.usage import CostKind
from kestrel.usage.accounting import AdvisoryBudget, summarize_resources
from kestrel.usage.efficiency import diagnose_efficiency, render_resources

app = typer.Typer(no_args_is_help=True)


def _report(
    paths: list[Path] | None,
    budget_usd: float | None,
    *,
    claude: bool = False,
    codex: bool = False,
    opencode: bool = False,
    gemini: bool = False,
):
    budgets = []
    if budget_usd is not None:
        budgets.append(
            AdvisoryBudget(
                dimension="cost", limit=budget_usd, currency="USD", cost_kind=CostKind.ESTIMATE
            )
        )
    try:
        sessions = read_saved_sessions(
            paths, claude=claude, codex=codex, opencode=opencode, gemini=gemini
        )
        return summarize_resources(sessions, budgets=budgets)
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc


@app.command("usage")
def usage_command(
    sessions: Annotated[
        list[Path] | None,
        typer.Argument(help="Saved sessions; defaults to this directory's Pi logs."),
    ] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Private structured resource report.")
    ] = False,
    budget_usd: Annotated[
        float | None,
        typer.Option(min=0, help="Advisory catalog-estimated assistant USD threshold."),
    ] = None,
    claude: ClaudeInput = False,
    codex: CodexInput = False,
    gemini: GeminiInput = False,
    opencode: OpenCodeInput = False,
) -> None:
    """Summarize observed resources without a verification manifest."""
    report = _report(
        sessions, budget_usd, claude=claude, codex=codex, opencode=opencode, gemini=gemini
    )
    typer.echo(report.model_dump_json(indent=2) if json_output else render_resources(report))


@app.command("efficiency")
def efficiency_command(
    sessions: Annotated[list[Path], typer.Argument(help="Saved Pi sessions.")],
    json_output: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Report measured failure patterns and resource coverage gaps."""
    findings = diagnose_efficiency(_report(sessions, None))
    if json_output:
        typer.echo(json.dumps([f.model_dump(mode="json") for f in findings], indent=2))
    else:
        typer.echo(
            "\n".join(f"{f.code} [{f.basis}]: {f.message}" for f in findings)
            or "No diagnostics triggered in the captured scope."
        )


if __name__ == "__main__":
    app()
