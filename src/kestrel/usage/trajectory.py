"""Compatibility projection of common accounting into the v1 Pi summary."""

import math
from collections import Counter
from decimal import Decimal
from typing import Literal

from kestrel.models.common import StrictModel
from kestrel.models.observation import Observation
from kestrel.models.usage import CostKind, TokenCounts
from kestrel.usage.accounting import summarize_observations, unique_observations


class Summary(StrictModel):
    assistant_messages: int
    messages_with_token_total: int
    assistant_tokens: TokenCounts | None
    assistant_cache_write_tokens: int | None
    provider_reported_usd_subtotal: float | None
    catalog_estimated_usd_subtotal: float | None
    assistant_messages_without_cost: int
    assistant_failures_or_aborts: int
    excluded_usage_records: int
    tool_results: int
    tool_failures: int
    tool_results_without_outcome: int
    finding_counts: dict[str, int]
    audit_seconds_sum: float | None
    probe_seconds_sum: float | None
    probe_timed_records: int
    monitor_outcomes: dict[str, int]
    budget_usd: float | None
    budget_status: Literal["above", "within_assistant_scope", "indeterminate"] | None


def summarize_pi_observations(
    observations: list[Observation], *, budget_usd: float | None = None
) -> Summary:
    """Preserve the v1 report signature and fields using the common accounting core.

    The historical USD budget combines available message costs of either reported or
    estimated basis. ResourceReport budgets select one explicit cost basis instead.
    """
    if budget_usd is not None and not (
        type(budget_usd) in (int, float) and 0 <= budget_usd < math.inf
    ):
        raise ValueError("budget must be a finite nonnegative USD amount")
    observations = unique_observations(observations)
    totals = summarize_observations(observations)
    usage = [
        o.usage
        for o in observations
        if o.kind == "assistant" and o.origin == "harness_recorded" and o.usage is not None
    ]
    cached_writes = [u.extra.get("cache_write_tokens") for u in usage]
    audits = [o.audit for o in observations if o.audit is not None]
    costs = {
        c.kind: c
        for c in totals.costs
        if c.currency == "USD" and c.kind in (CostKind.PROVIDER_OBSERVED, CostKind.ESTIMATE)
    }
    status = None
    if budget_usd is not None:
        known = sum(Decimal(str(cost.amount)) for cost in costs.values())
        if known > Decimal(str(budget_usd)):
            status = "above"
        elif costs and sum(c.measured_records for c in costs.values()) == totals.assistant_messages:
            status = "within_assistant_scope"
        else:
            status = "indeterminate"
    reported = costs.get(CostKind.PROVIDER_OBSERVED)
    estimated = costs.get(CostKind.ESTIMATE)
    return Summary(
        assistant_messages=totals.assistant_messages,
        messages_with_token_total=totals.token_coverage["total"],
        assistant_tokens=totals.tokens,
        assistant_cache_write_tokens=(
            sum(cached_writes)
            if cached_writes
            and None not in cached_writes
            and len(usage) == totals.assistant_messages
            else None
        ),
        provider_reported_usd_subtotal=reported.amount if reported else None,
        catalog_estimated_usd_subtotal=estimated.amount if estimated else None,
        assistant_messages_without_cost=(
            totals.assistant_messages - sum(c.measured_records for c in costs.values())
        ),
        assistant_failures_or_aborts=totals.assistant_failures,
        excluded_usage_records=sum(o.excluded_usage for o in observations),
        tool_results=totals.tool_results,
        tool_failures=totals.tool_failures,
        tool_results_without_outcome=totals.tool_results_without_outcome,
        finding_counts=dict(Counter(f.status.value for a in audits for f in a.findings)),
        audit_seconds_sum=totals.audit_seconds_sum,
        probe_seconds_sum=totals.probe_seconds_sum,
        probe_timed_records=totals.probe_timed_records,
        monitor_outcomes=dict(
            Counter(o.monitor_outcome for o in observations if o.monitor_outcome)
        ),
        budget_usd=budget_usd,
        budget_status=status,
    )
