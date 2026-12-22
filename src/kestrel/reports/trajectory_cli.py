"""CLI rendering for saved session reports."""

import json
import subprocess
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer
from pydantic import TypeAdapter, ValidationError

from kestrel.integrations.git_trailers import TRAILER, commit_findings
from kestrel.integrations.session_inputs import (
    ClaudeInput,
    CodexInput,
    GeminiInput,
    OpenCodeInput,
    read_saved_sessions,
)
from kestrel.reports.provenance import ResearchNote, build_research_record, write_research_export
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
    commits: Annotated[
        str | None,
        typer.Option(
            help="Git revision range whose Kestrel-Session trailers link commits to findings."
        ),
    ] = None,
) -> None:
    """Review historical findings saved by Kestrel, including corrected findings."""
    try:
        selected = read_saved_sessions(
            sessions, claude=claude, codex=codex, gemini=gemini, opencode=opencode, separate=True
        )
        record = build_research_record(selected)
        findings = record["findings"]
        linked = commit_findings(record, Path.cwd(), commits) if commits else None
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", None) or str(exc)
        raise typer.BadParameter(detail.strip()) from exc
    if linked is not None:
        _show_commits(linked, json_output)
        return
    if json_output:
        typer.echo(json.dumps(findings, indent=2))
    elif findings:
        for finding in findings:
            typer.echo(f"{finding['subject_id']}: {finding['status']} — {finding['detail']}")
    else:
        typer.echo("No recorded findings in the selected sessions. This is not a passing audit.")


def _show_commits(commits: list[dict], json_output: bool) -> None:
    if json_output:
        typer.echo(json.dumps(commits, indent=2))
        return
    if not commits:
        typer.echo(f"No commits in the range carry a {TRAILER} trailer.")
        return
    typer.echo(
        f"{TRAILER} trailers record sessions Kestrel saw active when each commit was made. "
        "They do not establish that a commit contains the checked bytes."
    )
    for commit in commits:
        typer.echo(f"{commit['commit'][:12]} {commit['subject']}")
        typer.echo(f"  sessions: {', '.join(commit['sessions'])}")
        if commit["missing_sessions"]:
            typer.echo(f"  not selected: {', '.join(commit['missing_sessions'])}")
        if commit["open_failures"]:
            typer.echo(
                f"  {len(commit['open_failures'])} failed check(s) without a passing recheck "
                "before this commit:"
            )
            for ref in commit["open_failures"]:
                typer.echo(f"    {ref}")
        if commit["unordered_findings"]:
            typer.echo(
                f"  {len(commit['unordered_findings'])} finding(s) lack a timestamp "
                "and were not ordered against the commit."
            )


class TraceRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


def report_command(
    out: Annotated[Path | None, typer.Option(help="New local export directory.")] = None,
    sessions: Sessions = None,
    private: Annotated[
        bool, typer.Option(help="Include linked records and individual findings.")
    ] = False,
    codex: CodexInput = False,
    claude: ClaudeInput = False,
    gemini: GeminiInput = False,
    opencode: OpenCodeInput = False,
    trace_role: Annotated[
        list[TraceRole] | None,
        typer.Option(help="Retain selected Pi message text; repeat for each role."),
    ] = None,
    trace_project: Annotated[
        Path | None, typer.Option(help="Exact project directory recorded by the Pi session.")
    ] = None,
    trace_session_id: Annotated[
        str | None, typer.Option(help="Pin the native session ID shown by preview.")
    ] = None,
    archive: Annotated[
        Path | None, typer.Option(help="Existing local directory for checksummed trace snapshots.")
    ] = None,
    preview: Annotated[
        bool, typer.Option(help="Show trace scope without writing content.")
    ] = False,
    trajectory_html: Annotated[
        bool,
        typer.Option(help="Include a standalone activity and evidence view in a private export."),
    ] = False,
    notes: Annotated[
        Path | None, typer.Option(help="Local JSON array of scientific notes for a private export.")
    ] = None,
    astra: Annotated[
        bool, typer.Option(help="Index aggregate report files as ASTRA 0.1.0 inputs.")
    ] = False,
) -> None:
    """Export recorded research and a methods disclosure draft for review."""
    try:
        if (trajectory_html or notes is not None) and not private:
            raise ValueError("--trajectory-html and --notes require --private")
        if astra and private:
            raise ValueError("--astra requires an aggregate report without --private")
        if (
            trace_role
            or trace_project is not None
            or trace_session_id is not None
            or archive
            or preview
        ):
            if astra:
                raise ValueError("--astra requires --out and an aggregate report")
            if trajectory_html or notes is not None:
                raise ValueError(
                    "export retained trace text separately from trajectory HTML and notes"
                )
            if (
                not private
                or not trace_role
                or trace_project is None
                or not sessions
                or len(sessions) != 1
                or any((codex, claude, gemini, opencode))
            ):
                raise ValueError(
                    "trace export requires --private, --trace-role, --trace-project, "
                    "and exactly one explicit Pi session file"
                )
            from kestrel.reports.trace import trace_report

            result = trace_report(
                sessions[0],
                trace_project,
                [role.value for role in trace_role],
                out=out,
                archive=archive,
                session_id=trace_session_id,
                preview=preview,
            )
            typer.echo(json.dumps(result, indent=2))
            return
        if out is None:
            raise ValueError("provide --out for a new local export directory")
        selected = read_saved_sessions(
            sessions, claude=claude, codex=codex, gemini=gemini, opencode=opencode, separate=True
        )
        try:
            annotations = (
                TypeAdapter(list[ResearchNote]).validate_json(notes.read_bytes())
                if notes is not None
                else []
            )
        except ValidationError as exc:
            raise ValueError(
                "invalid notes JSON; expected an array of ResearchNote objects"
            ) from exc
        write_research_export(
            selected,
            out,
            private=private,
            notes=annotations,
            trajectory_html=trajectory_html,
            astra=astra,
        )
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
