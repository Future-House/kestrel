"""Resource handlers for root CLI registration by the integration owner.

Until registration, use ``python -m kestrel.usage.cli usage SESSION... --json`` or
``python -m kestrel.usage.cli efficiency SESSION...``. These commands need no scientific
manifest. Project discovery should supply ObservedSession objects to summarize_resources;
this module deliberately does not implement another session locator.
"""

import json
from pathlib import Path
from typing import Annotated

import typer

from kestrel.integrations.pi_session import read_pi_session
from kestrel.models.usage import CostKind
from kestrel.usage.accounting import AdvisoryBudget, summarize_resources
from kestrel.usage.efficiency import diagnose_efficiency, render_resources

app = typer.Typer(no_args_is_help=True)


def _report(paths: list[Path], budget_usd: float | None):
    budgets = []
    if budget_usd is not None:
        budgets.append(
            AdvisoryBudget(
                dimension="cost", limit=budget_usd, currency="USD", cost_kind=CostKind.ESTIMATE
            )
        )
    try:
        return summarize_resources((read_pi_session(path) for path in paths), budgets=budgets)
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc


@app.command("usage")
def usage_command(
    sessions: Annotated[
        list[Path], typer.Argument(help="Saved Pi sessions; all captured branches count.")
    ],
    json_output: Annotated[
        bool, typer.Option("--json", help="Private structured resource report.")
    ] = False,
    budget_usd: Annotated[
        float | None,
        typer.Option(min=0, help="Advisory catalog-estimated assistant USD threshold."),
    ] = None,
) -> None:
    """Summarize observed resources without a verification manifest."""
    report = _report(sessions, budget_usd)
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
