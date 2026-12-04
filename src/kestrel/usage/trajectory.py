"""Summarize measured Pi assistant usage and observed coverage."""

import math
from collections import Counter
from decimal import Decimal
from typing import Literal

from kestrel.models.common import StrictModel
from kestrel.models.observation import Observation
from kestrel.models.usage import CostKind, TokenCounts
from kestrel.usage.aggregate import sum_snapshots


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
    """Project Pi observations without treating unmeasured work as zero."""
    if budget_usd is not None and not (
        type(budget_usd) in (int, float) and 0 <= budget_usd < math.inf
    ):
        raise ValueError("budget must be a finite nonnegative USD amount")
    usage = [o.usage for o in observations if o.usage is not None]
    summed = sum_snapshots(usage)
    token_coverage = sum(u.tokens.total is not None for u in usage)
    tokens = summed.tokens if summed else None
    if tokens is not None and token_coverage != len(usage):
        # The generic aggregator can infer totals from input + output; in Pi, this
        # can omit cache reads/writes, so require an explicit total for every message.
        tokens.total = None
    cached_writes = [u.extra.get("cache_write_tokens") for u in usage]
    audits = [o.audit for o in observations if o.audit is not None]
    probes = [o.probe_elapsed_seconds for o in observations if o.probe_elapsed_seconds is not None]
    tools = [o for o in observations if o.kind == "tool_result"]
    costs = [u.cost for u in usage if u.cost is not None]
    reported = [c.amount for c in costs if c.kind == CostKind.PROVIDER_OBSERVED]
    estimated = [c.amount for c in costs if c.kind == CostKind.ESTIMATE]
    status = None
    if budget_usd is not None:
        known = sum(Decimal(str(cost)) for cost in reported + estimated)
        if known > Decimal(str(budget_usd)):
            status = "above"
        elif costs and len(costs) == len(usage):
            status = "within_assistant_scope"
        else:
            status = "indeterminate"
    return Summary(
        assistant_messages=len(usage),
        messages_with_token_total=token_coverage,
        assistant_tokens=tokens,
        assistant_cache_write_tokens=(
            sum(cached_writes) if cached_writes and None not in cached_writes else None
        ),
        provider_reported_usd_subtotal=math.fsum(reported) if reported else None,
        catalog_estimated_usd_subtotal=math.fsum(estimated) if estimated else None,
        assistant_messages_without_cost=len(usage) - len(costs),
        assistant_failures_or_aborts=sum(o.failed is True for o in observations if o.usage),
        excluded_usage_records=sum(o.excluded_usage for o in observations),
        tool_results=len(tools),
        tool_failures=sum(o.failed is True for o in tools),
        tool_results_without_outcome=sum(o.failed is None for o in tools),
        finding_counts=dict(Counter(f.status.value for a in audits for f in a.findings)),
        audit_seconds_sum=math.fsum(a.elapsed_seconds for a in audits) if audits else None,
        probe_seconds_sum=math.fsum(probes) if probes else None,
        probe_timed_records=len(probes),
        monitor_outcomes=dict(
            Counter(o.monitor_outcome for o in observations if o.monitor_outcome)
        ),
        budget_usd=budget_usd,
        budget_status=status,
    )
