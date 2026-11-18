"""Read-only mapping from Edison ``get_job_event_usage`` onto ``UsageSnapshot``.

This is not an agent-under-test adapter and does not cancel jobs. It does not import
``edison-client``; tests pass a fake client. Live behavior of the endpoint (freshness,
child coverage, billed cost, cancellation) has **not** been verified against a deployment.

Observed ``edison-client`` 0.18.0 (local install): ``EdisonClient.get_job_event_usage(
execution_id: UUID, execution_type: ExecutionType) -> JobEventUsageResponse``. The
response models require ``ge=0`` ints/floats for token and USD fields, so a successful
parse cannot represent those fields as missing; zeros in a parsed response are therefore
recorded as provider-observed zeros, not as unknown.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from kestrel.models.usage import (
    ChildOverlap,
    Completeness,
    CostAmount,
    CostKind,
    ModelBreakdown,
    TokenCounts,
    UsageQuery,
    UsageScope,
    UsageSnapshot,
    UsageSource,
)


@runtime_checkable
class EdisonUsageClient(Protocol):
    def get_job_event_usage(self, execution_id: Any, execution_type: Any) -> Any: ...


def _as_str(value: Any) -> str:
    if hasattr(value, "value"):
        return str(value.value)
    return str(value)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def snapshot_from_job_event_usage(
    response: Any,
    *,
    collected_at: str | None = None,
    query: UsageQuery | None = None,
) -> UsageSnapshot:
    """Map a ``JobEventUsageResponse``-shaped object. Does not add parent+subagent totals.

    ``subagent_*`` is the SDK's project/persona *tree remainder*, not proven descendants of
    the requested execution. ``executions[]`` may list every peer trajectory. Do not sum
    sibling sessions' ``subagent_*``. ``child_overlap`` stays ``unknown``.
    """
    requested_id = _as_str(getattr(response, "execution_id", "") or "") or None
    requested_type = _as_str(getattr(response, "execution_type", "") or "") or None
    q = query or UsageQuery(
        execution_id=requested_id,
        execution_type=requested_type,
        provider="edison",
    )
    parent = TokenCounts(
        input=getattr(response, "input_token_count", None),
        output=getattr(response, "completion_token_count", None),
        total=None,
    )
    child = TokenCounts(
        input=getattr(response, "subagent_input_token_count", None),
        output=getattr(response, "subagent_completion_token_count", None),
        total=None,
    )
    usd = getattr(response, "cost_usd", None)
    child_usd = getattr(response, "subagent_cost_usd", None)
    by_model: list[ModelBreakdown] = []
    extra_execs: list[dict[str, Any]] = []
    for ex in getattr(response, "executions", None) or []:
        extra_execs.append(
            {
                "execution_id": _as_str(getattr(ex, "execution_id", "")),
                "execution_type": _as_str(getattr(ex, "execution_type", "")),
                "agent": getattr(ex, "agent", None),
            }
        )
        for mu in getattr(ex, "by_model", None) or []:
            by_model.append(
                ModelBreakdown(
                    model=str(getattr(mu, "model", "")),
                    provider="edison",
                    tokens=TokenCounts(
                        input=getattr(mu, "input_token_count", None),
                        output=getattr(mu, "completion_token_count", None),
                    ),
                    cost=CostAmount(
                        amount=getattr(mu, "cost_usd", None),
                        currency="USD",
                        kind=CostKind.PROVIDER_OBSERVED,
                        attribution_scope="execution_model",
                    ),
                )
            )
    missing = [
        "cached_tokens",
        "reasoning_tokens",
        "started_at",
        "ended_at",
        "elapsed_seconds",
        "billed_invoice",
    ]
    extra_ids = [row["execution_id"] for row in extra_execs if row.get("execution_id")]
    child_ids = [
        row["execution_id"]
        for row in extra_execs
        if row.get("execution_id") and row["execution_id"] != requested_id
    ]
    return UsageSnapshot(
        scope=UsageScope.EXECUTION,
        query=q,
        provider="edison",
        source=UsageSource.PROVIDER_OBSERVED,
        completeness=Completeness.UNKNOWN,
        includes_children=False,
        child_overlap=ChildOverlap.UNKNOWN,
        collected_at=collected_at or _now(),
        tokens=parent,
        child_tokens=child,
        cost=CostAmount(
            amount=usd,
            currency="USD" if usd is not None else None,
            kind=CostKind.PROVIDER_OBSERVED,
            attribution_scope="requested_execution",
        ),
        child_cost=CostAmount(
            amount=child_usd,
            currency="USD" if child_usd is not None else None,
            kind=CostKind.PROVIDER_OBSERVED,
            attribution_scope="subagent_tree",
        ),
        by_model=by_model,
        missing_fields=missing,
        notes=(
            "Mapped from edison-client JobEventUsageResponse. Unprefixed totals are the "
            "requested execution. subagent_* is every other trajectory in the "
            "project/persona tree (SDK), not proven descendants. executions[] may repeat "
            "the whole peer set. Store child execution_ids; do not add parent+subagent "
            "and do not add sibling sessions' subagent_*. cost_usd is provider-observed, "
            "not an invoice. Cached/reasoning token fields are absent. Completeness and "
            "real-time updates are unverified."
        ),
        extra={
            "executions": extra_execs,
            "n_executions": len(extra_execs),
            "child_execution_ids": child_ids,
            "requested_id_in_executions": bool(requested_id and requested_id in extra_ids),
        },
    )


class _ExecutionTypeArg:
    def __init__(self, value: str):
        self.value = value

    def __str__(self) -> str:
        return self.value


def execution_type_arg(etype: Any) -> Any:
    """``get_job_event_usage`` needs an object with ``.value`` (SDK enum) or a fake string."""
    if etype is None or hasattr(etype, "value"):
        return etype
    return _ExecutionTypeArg(str(etype))


class EdisonUsageCollector:
    """Read-only collector. ``execution_type`` should be the provider's enum or its value."""

    def __init__(self, client: EdisonUsageClient, *, execution_type: Any = "session"):
        self.client = client
        self.execution_type = execution_type

    def collect(self, query: UsageQuery) -> UsageSnapshot | None:
        eid = query.execution_id
        if not eid:
            return None
        etype = query.execution_type if query.execution_type is not None else self.execution_type
        response = self.client.get_job_event_usage(eid, execution_type_arg(etype))
        if response is None:
            return None
        q = query.model_copy(update={"provider": query.provider or "edison"})
        return snapshot_from_job_event_usage(response, query=q)
