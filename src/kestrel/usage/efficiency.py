"""Deterministic diagnostics, not scientific value judgments or an optimizer."""

from collections import defaultdict
from typing import Literal

from pydantic import Field

from kestrel.models.common import StrictModel
from kestrel.usage.accounting import ResourceReport


class EfficiencyFinding(StrictModel):
    code: str
    basis: Literal["measured", "coverage_gap", "advisory"]
    message: str
    observation_refs: list[tuple[str, str, str]] = Field(default_factory=list)
    measurements: dict[str, float | int] = Field(default_factory=dict)


def diagnose_efficiency(report: ResourceReport) -> list[EfficiencyFinding]:
    """Report coverage and repeated failures without inferring retries or waste.

    Exact duplicate retrievals/computation require invocation input digests that the
    common observations do not currently carry. Expense alone is not a finding.
    """
    findings = []
    totals = report.totals
    gaps = {
        f"missing_tokens_{field}": totals.assistant_messages - count
        for field, count in totals.token_coverage.items()
        if count < totals.assistant_messages
    }
    if totals.messages_without_cost:
        gaps["missing_cost"] = totals.messages_without_cost
    if gaps:
        findings.append(
            EfficiencyFinding(
                code="resource_coverage",
                basis="coverage_gap",
                measurements=gaps,
                message=(
                    "Some assistant resource measurements are unavailable; "
                    "subtotals are not complete consumption."
                ),
            )
        )
    if report.interrupted_sessions:
        findings.append(
            EfficiencyFinding(
                code="interrupted_capture",
                basis="coverage_gap",
                message="A partial source tail was ignored. Reread after the writer completes it.",
                measurements={"sessions": report.interrupted_sessions},
            )
        )
    if report.collapsed_observations:
        findings.append(
            EfficiencyFinding(
                code="replayed_observations",
                basis="measured",
                message=(
                    "Repeated source observations were collapsed, "
                    "not counted as repeated execution."
                ),
                measurements={"collapsed": report.collapsed_observations},
            )
        )
    failures = defaultdict(list)
    for record in report.records:
        o = record.observation
        if o.kind == "tool_result" and o.failed is True:
            failures[record.source_format, record.session_id, o.tool_name].append(
                (record.source_format, record.session_id, o.id)
            )
    for (_, _, tool), refs in sorted(failures.items(), key=lambda item: str(item[0])):
        if len(refs) > 1:
            findings.append(
                EfficiencyFinding(
                    code="repeated_tool_failures",
                    basis="measured",
                    observation_refs=refs,
                    measurements={"failed_results": len(refs)},
                    message=(
                        f"Multiple failed results for tool {tool!r}; "
                        "inspect inputs before calling them retries or redundant work."
                    ),
                )
            )
    for result in report.budgets:
        if result.status == "above":
            findings.append(
                EfficiencyFinding(
                    code="advisory_budget_exceeded",
                    basis="advisory",
                    measurements={
                        "known_consumption": result.known_consumption,
                        "limit": result.budget.limit,
                    },
                    message=(
                        f"Captured {result.budget.dimension} exceeds the advisory threshold "
                        f"({result.budget.currency or 'native units'}, "
                        f"{result.budget.cost_kind or 'measured'}); no enforcement is implied."
                    ),
                )
            )
    return findings


def render_resources(report: ResourceReport) -> str:
    """Concise private terminal report. JSON uses ResourceReport.model_dump_json()."""
    t = report.totals
    lines = [
        f"Sessions: {report.sessions}; partial tails: {report.interrupted_sessions}",
        f"Assistant messages: {t.assistant_messages}; usage records: {t.usage_records}",
        f"Tokens (known subtotal): {t.known_token_subtotals.total}; "
        f"coverage: {t.token_coverage['total']}/{t.assistant_messages}",
    ]
    for cost in t.costs:
        lines.append(
            f"Cost subtotal: {cost.amount:g} {cost.currency or 'unknown currency'} "
            f"({cost.kind.value}); coverage: {cost.measured_records}/{t.assistant_messages}"
        )
    lines.extend(
        [
            f"Messages without cost: {t.messages_without_cost}",
            f"Tool results: {t.tool_results}; failures: {t.tool_failures}; "
            f"unknown outcomes: {t.tool_results_without_outcome}",
            f"Kestrel audit seconds (sum): {t.audit_seconds_sum}; "
            f"probe seconds (sum, includes audit): {t.probe_seconds_sum}",
            f"Kestrel usage records: {len(t.kestrel_usage)}; "
            "absent records do not imply zero overhead",
            f"Captured model interval union seconds: {t.measured_interval_union_seconds}",
        ]
    )
    for result in report.budgets:
        lines.append(
            f"Advisory {result.budget.dimension} budget: {result.status}; "
            f"complete coverage: {result.coverage_complete}"
        )
    lines.extend(f"Limitation: {limitation}" for limitation in report.limitations)
    return "\n".join(lines)
