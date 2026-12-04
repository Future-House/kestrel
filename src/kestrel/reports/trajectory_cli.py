"""CLI rendering for saved session reports."""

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
from kestrel.reports.provenance import build_research_record, write_research_export
from kestrel.verification.trajectory import read_pi_trajectory

Sessions = Annotated[
    list[Path] | None, typer.Argument(help="Saved sessions; defaults to cwd's Pi logs.")
]


def findings_command(
    sessions: Sessions = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Emit private linked findings.")
    ] = False,
    claude: ClaudeInput = False,
    codex: CodexInput = False,
    gemini: GeminiInput = False,
    opencode: OpenCodeInput = False,
) -> None:
    """Review historical findings saved by Kestrel, including corrected findings."""
    try:
        selected = read_saved_sessions(
            sessions, claude=claude, codex=codex, gemini=gemini, opencode=opencode, separate=True
        )
        findings = build_research_record(selected)["findings"]
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    if json_output:
        typer.echo(json.dumps(findings, indent=2))
    elif findings:
        for finding in findings:
            typer.echo(f"{finding['subject_id']}: {finding['status']} — {finding['detail']}")
    else:
        typer.echo("No recorded findings in the selected sessions. This is not a passing audit.")


def report_command(
    out: Annotated[Path, typer.Option(help="New local export directory.")],
    sessions: Sessions = None,
    private: Annotated[
        bool, typer.Option(help="Include linked records and individual findings.")
    ] = False,
    codex: CodexInput = False,
    claude: ClaudeInput = False,
    gemini: GeminiInput = False,
    opencode: OpenCodeInput = False,
) -> None:
    """Export recorded research and a methods disclosure draft for review."""
    try:
        selected = read_saved_sessions(
            sessions, claude=claude, codex=codex, gemini=gemini, opencode=opencode, separate=True
        )
        write_research_export(selected, out, private=private)
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(out)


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
