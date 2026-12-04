"""Read-only resource reports over discovered observations, without a protocol manifest.

Pass discovered ``ObservedSession`` objects to ``summarize_resources``. The caller
selects project membership; no project discovery implementation is assumed here.
Discovery, source persistence, pricing lookup and scientific outcome judgments belong to
other interfaces. Reports are private: model/tool labels and session identities survive.
Only assistant-message usage is additive here. Nested tool usage, cumulative snapshots,
and external billing records must not be injected as independent assistant messages.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import Field, model_validator

from kestrel.models.common import StrictModel
from kestrel.models.observation import Observation, ObservedSession
from kestrel.models.usage import CostKind, TokenCounts, UsageSnapshot
from kestrel.usage.aggregate import add_token_counts


def unique_observations(observations: list[Observation]) -> list[Observation]:
    """Collapse exact replays within one source session; reject identity conflicts."""
    seen: dict[str, Observation] = {}
    for observation in observations:
        previous = seen.get(observation.id)
        if previous is not None and previous != observation:
            raise ValueError(f"conflicting observation {observation.id!r}")
        seen[observation.id] = observation
    return list(seen.values())


class ResourceRecord(StrictModel):
    """Source-scoped identity plus unchanged measurements and explicit associations."""

    source_format: str
    session_id: str
    observation: Observation
    associations: dict[str, str] = Field(default_factory=dict)


class CostSubtotal(StrictModel):
    currency: str | None
    kind: CostKind
    amount: float
    measured_records: int


class ResourceTotals(StrictModel):
    assistant_messages: int
    usage_records: int
    token_coverage: dict[str, int]
    tokens: TokenCounts | None
    known_token_subtotals: TokenCounts
    costs: list[CostSubtotal]
    messages_without_cost: int
    tool_results: int
    tool_failures: int
    tool_results_without_outcome: int
    assistant_failures: int
    kestrel_usage: list[UsageSnapshot]
    audit_seconds_sum: float | None
    probe_seconds_sum: float | None
    probe_timed_records: int
    measured_interval_union_seconds: float | None
    messages_with_valid_interval: int


class Attribution(StrictModel):
    dimension: str
    label: str | None
    totals: ResourceTotals


class AdvisoryBudget(StrictModel):
    """Threshold for captured assistant work, never an execution or billing limit.

    ``tokens`` uses explicit total-token counts, ``duration`` uses the union of
    timezone-aware model intervals in seconds, and ``cost`` uses one currency and
    cost kind. A known subtotal above the limit is informative even with gaps;
    below-threshold incomplete measurements cannot establish compliance.
    """

    dimension: Literal["cost", "tokens", "duration"]
    limit: float = Field(ge=0, allow_inf_nan=False)
    currency: str | None = None
    cost_kind: CostKind | None = None

    @model_validator(mode="after")
    def cost_basis(self):
        if self.dimension == "cost" and (not self.currency or self.cost_kind is None):
            raise ValueError("cost budgets require currency and cost_kind")
        if self.dimension != "cost" and (self.currency is not None or self.cost_kind is not None):
            raise ValueError("currency and cost_kind apply only to cost budgets")
        return self


class BudgetResult(StrictModel):
    budget: AdvisoryBudget
    known_consumption: float | None
    coverage_complete: bool
    status: Literal["above", "within_observed_scope", "indeterminate"]
    scope: str = "captured harness assistant work across supplied sessions"


class ResourceReport(StrictModel):
    schema_version: Literal["kestrel.resource_report/v1"] = "kestrel.resource_report/v1"
    sessions: int
    interrupted_sessions: int
    collapsed_observations: int
    totals: ResourceTotals
    attribution: list[Attribution]
    budgets: list[BudgetResult]
    records: list[ResourceRecord]
    limitations: list[str]


def _interval(usage: UsageSnapshot) -> tuple[float, float] | None:
    if not usage.started_at or not usage.ended_at:
        return None
    try:
        start = datetime.fromisoformat(usage.started_at)
        end = datetime.fromisoformat(usage.ended_at)
        if start.utcoffset() is None or end.utcoffset() is None:
            return None
        a, b = start.timestamp(), end.timestamp()
        return (a, b) if a <= b and math.isfinite(a) and math.isfinite(b) else None
    except (ValueError, OverflowError):
        return None


def _interval_union(intervals: list[tuple[float, float]]) -> float | None:
    if not intervals:
        return None
    intervals = sorted(intervals)
    start, end = intervals[0]
    total = 0.0
    for a, b in intervals[1:]:
        if a > end:
            total += end - start
            start, end = a, b
        else:
            end = max(end, b)
    return total + end - start


def summarize_observations(observations: list[Observation]) -> ResourceTotals:
    """Sum already source-deduplicated, disjoint assistant-message observations.

    Use summarize_resources for session-scoped replay handling. Bare observation IDs
    cannot deduplicate records from multiple source sessions safely.
    """
    assistants = [
        o for o in observations if o.kind == "assistant" and o.origin == "harness_recorded"
    ]
    usage = [o.usage for o in assistants if o.usage is not None]
    fields = tuple(TokenCounts.model_fields)
    coverage = {field: sum(getattr(u.tokens, field) is not None for u in usage) for field in fields}
    subtotals = TokenCounts(
        **{
            field: sum(
                getattr(u.tokens, field) for u in usage if getattr(u.tokens, field) is not None
            )
            if coverage[field]
            else None
            for field in fields
        }
    )
    tokens = None
    if usage:
        tokens = usage[0].tokens.model_copy()
        for u in usage[1:]:
            tokens = add_token_counts(tokens, u.tokens)
        # Explicit totals only: input/output may omit Pi cache writes and reads.
        tokens = TokenCounts(
            **{
                field: getattr(tokens, field) if coverage[field] == len(assistants) else None
                for field in fields
            }
        )
    costs: dict[tuple[str | None, CostKind], list[Decimal]] = defaultdict(list)
    for u in usage:
        if u.cost and u.cost.amount is not None and math.isfinite(u.cost.amount):
            costs[u.cost.currency, u.cost.kind].append(Decimal(str(u.cost.amount)))
    tools = [o for o in observations if o.kind == "tool_result"]
    audits = [o.audit.elapsed_seconds for o in observations if o.audit is not None]
    probes = [o.probe_elapsed_seconds for o in observations if o.probe_elapsed_seconds is not None]
    intervals = [interval for u in usage if (interval := _interval(u)) is not None]
    return ResourceTotals(
        assistant_messages=len(assistants),
        usage_records=len(usage),
        token_coverage=coverage,
        tokens=tokens,
        known_token_subtotals=subtotals,
        costs=[
            CostSubtotal(
                currency=currency,
                kind=kind,
                amount=float(sum(values)),
                measured_records=len(values),
            )
            for (currency, kind), values in sorted(costs.items(), key=lambda item: str(item[0]))
        ],
        messages_without_cost=len(assistants) - sum(map(len, costs.values())),
        tool_results=len(tools),
        tool_failures=sum(o.failed is True for o in tools),
        tool_results_without_outcome=sum(o.failed is None for o in tools),
        assistant_failures=sum(o.failed is True for o in assistants),
        kestrel_usage=[o.usage for o in observations if o.origin == "kestrel_reported" and o.usage],
        audit_seconds_sum=math.fsum(audits) if audits else None,
        probe_seconds_sum=math.fsum(probes) if probes else None,
        probe_timed_records=len(probes),
        measured_interval_union_seconds=_interval_union(intervals),
        messages_with_valid_interval=len(intervals),
    )


def _budget(budget: AdvisoryBudget, totals: ResourceTotals, interrupted: bool) -> BudgetResult:
    n = totals.assistant_messages
    if budget.dimension == "tokens":
        known = totals.known_token_subtotals.total
        covered = totals.token_coverage["total"]
    elif budget.dimension == "duration":
        known = totals.measured_interval_union_seconds
        covered = totals.messages_with_valid_interval
    else:
        cost = next(
            (
                c
                for c in totals.costs
                if c.kind == budget.cost_kind and c.currency == budget.currency
            ),
            None,
        )
        known = cost.amount if cost else None
        covered = cost.measured_records if cost else 0
    complete = bool(n) and covered == n and not interrupted
    status = "indeterminate"
    if known is not None and Decimal(str(known)) > Decimal(str(budget.limit)):
        status = "above"
    elif known is not None and complete:
        status = "within_observed_scope"
    return BudgetResult(
        budget=budget, known_consumption=known, coverage_complete=complete, status=status
    )


def summarize_resources(
    sessions: Iterable[ObservedSession],
    *,
    budgets: Iterable[AdvisoryBudget] = (),
    associations: Mapping[tuple[str, str, str], Mapping[str, str]] | None = None,
) -> ResourceReport:
    """Aggregate the supplied discovery scope, preserving all captured branches.

    Identities are (source_format, native_session_id, observation_id). Shared ancestors
    in copies of the same session collapse; different native sessions stay distinct.
    Changed complete records fail closed. Forks with new native session IDs need an
    explicit upstream ancestry contract; matching content alone cannot establish it.
    Associations use these same identities and are supplied by provenance, never
    inferred from text, filenames, finding counts or ``UsageQuery.run_id``.
    """
    records: dict[tuple[str, str, str], ResourceRecord] = {}
    prefixes: dict[tuple[str, str], tuple[int, bool]] = {}
    collapsed = 0
    has_fork = False
    for session in sessions:
        identity = (session.source_format, session.session_id)
        has_fork |= session.has_parent_session
        if has_fork and any(other != identity for other in prefixes):
            raise ValueError(
                "Cannot combine forked sessions without risking double-counting ancestor history. "
                "Select one session, or use report for separate session summaries."
            )
        prefix = (session.complete_lines, session.ignored_partial_tail)
        previous = prefixes.get(identity)
        if previous is None or prefix[0] > previous[0]:
            prefixes[identity] = prefix
        elif prefix[0] == previous[0]:
            prefixes[identity] = (prefix[0], previous[1] and prefix[1])
        unique = unique_observations(session.observations)
        collapsed += len(session.observations) - len(unique)
        for observation in unique:
            key = (*identity, observation.id)
            record = ResourceRecord(
                source_format=identity[0],
                session_id=identity[1],
                observation=observation,
                associations=dict((associations or {}).get(key, {})),
            )
            if key in records:
                if records[key] != record:
                    raise ValueError(
                        f"conflicting observation in session {session.session_id!r}: "
                        f"{observation.id!r}"
                    )
                collapsed += 1
            else:
                records[key] = record
    ordered = [records[key] for key in sorted(records)]
    groups: dict[tuple[str, str | None], list[ResourceRecord]] = defaultdict(list)
    for record in ordered:
        o = record.observation
        groups["session", f"{record.source_format}:{record.session_id}"].append(record)
        if o.kind == "assistant" and o.origin == "harness_recorded":
            groups["model", o.usage.model if o.usage else None].append(record)
            groups["provider", o.usage.provider if o.usage else None].append(record)
        if o.kind == "tool_result":
            groups["tool", o.tool_name].append(record)
        for dimension, label in record.associations.items():
            if dimension not in {"activity", "experiment", "stage", "objective", "artifact"}:
                raise ValueError(f"unsupported attribution dimension {dimension!r}")
            groups[dimension, label].append(record)
    totals = summarize_observations([r.observation for r in ordered])
    interrupted = sum(partial for _, partial in prefixes.values())
    return ResourceReport(
        sessions=len(prefixes),
        interrupted_sessions=interrupted,
        collapsed_observations=collapsed,
        totals=totals,
        records=ordered,
        attribution=[
            Attribution(
                dimension=dimension,
                label=label,
                totals=summarize_observations([r.observation for r in rows]),
            )
            for (dimension, label), rows in sorted(groups.items(), key=lambda item: str(item[0]))
        ],
        budgets=[_budget(b, totals, bool(interrupted)) for b in budgets],
        limitations=[
            "Coverage describes supplied observations, not all project work or billed expenditure.",
            "Only harness assistant usage is additive; "
            "nested, compaction and cumulative usage is excluded.",
            "Catalog estimates retain captured assumptions; "
            "historical rates and invoices are not reconstructed.",
            "Known forks are not combined with other sessions; "
            "a single fork includes only history captured by its selected source.",
            "Interval unions measure captured model intervals, "
            "not total researcher or project elapsed time.",
            "Audit and probe durations overlap; "
            "neither their sum nor their ratio measures total monitoring overhead.",
            "Tool results are observed completions, not a complete invocation or retry count.",
            "Attribution groups are alternative projections; do not add across dimensions.",
            "Compute, paid tools, researcher effort and experimental expenditure "
            "are unavailable unless separately recorded upstream.",
            "Scientific outcomes and resource totals remain separate; "
            "finding counts do not establish scientific productivity.",
        ],
    )
