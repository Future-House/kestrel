"""Client-side wall-clock snapshot for an agent-under-test run."""

from __future__ import annotations

from kestrel.models.usage import (
    Completeness,
    TokenCounts,
    UsageQuery,
    UsageScope,
    UsageSnapshot,
    UsageSource,
)


def wall_clock_snapshot(
    *,
    started_at: str,
    ended_at: str,
    elapsed_seconds: float,
    query: UsageQuery | None = None,
    collected_at: str | None = None,
) -> UsageSnapshot:
    return UsageSnapshot(
        scope=UsageScope.RUN,
        query=query or UsageQuery(),
        source=UsageSource.CLIENT_WALL_CLOCK,
        completeness=Completeness.PARTIAL,
        includes_children=None,
        collected_at=collected_at or ended_at,
        started_at=started_at,
        ended_at=ended_at,
        elapsed_seconds=elapsed_seconds,
        tokens=TokenCounts(),
        missing_fields=[
            "tokens.input",
            "tokens.output",
            "tokens.total",
            "cost.amount",
            "provider",
        ],
        notes="Kestrel client wall clock only; provider tokens/cost not attached.",
    )


def overlay_wall_clock(snap: UsageSnapshot, wall: UsageSnapshot) -> UsageSnapshot:
    """Keep provider counters; fill timing only where the provider snapshot has none."""
    data = snap.model_dump()
    if data.get("started_at") is None:
        data["started_at"] = wall.started_at
    if data.get("ended_at") is None:
        data["ended_at"] = wall.ended_at
    if data.get("elapsed_seconds") is None:
        data["elapsed_seconds"] = wall.elapsed_seconds
    src = snap.source
    if src != UsageSource.CLIENT_WALL_CLOCK:
        data["source"] = UsageSource.MIXED.value if src != UsageSource.MIXED else src.value
    data["completeness"] = Completeness.PARTIAL.value
    notes = [snap.notes, "client wall clock overlaid"]
    data["notes"] = "; ".join(n for n in notes if n)
    filled = {"elapsed_seconds", "started_at", "ended_at"}
    data["missing_fields"] = [n for n in snap.missing_fields if n not in filled]
    return UsageSnapshot.model_validate(data)
