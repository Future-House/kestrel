"""Deterministic combination of usage snapshots. Never treats missing as zero."""

from __future__ import annotations

from datetime import datetime

from kestrel.models.usage import (
    ChildOverlap,
    Completeness,
    CostAmount,
    CostKind,
    EventPresence,
    ExecutionUsageStatus,
    ReconciledExecution,
    TokenCounts,
    TurnAttribution,
    UsageSnapshot,
    UsageSource,
    UsageSupplement,
)


def token_subtotal(counts: TokenCounts) -> int | None:
    """Known total: explicit ``total``, else input+output when both are present.

    Cached/reasoning are not added (they may already sit inside input/output).
    """
    if counts.total is not None:
        return counts.total
    if counts.input is not None and counts.output is not None:
        return counts.input + counts.output
    return None


def _add_optional_int(a: int | None, b: int | None) -> int | None:
    if a is None or b is None:
        return None
    return a + b


def add_token_counts(a: TokenCounts, b: TokenCounts) -> TokenCounts:
    """Component-wise sum. A missing addend makes that component missing (not zero)."""
    total = _add_optional_int(a.total, b.total)
    if total is None:
        sa, sb = token_subtotal(a), token_subtotal(b)
        total = _add_optional_int(sa, sb)
    return TokenCounts(
        input=_add_optional_int(a.input, b.input),
        output=_add_optional_int(a.output, b.output),
        total=total,
        cached=_add_optional_int(a.cached, b.cached),
        reasoning=_add_optional_int(a.reasoning, b.reasoning),
    )


def combine_parent_and_child(snap: UsageSnapshot) -> TokenCounts | None:
    """Sum parent and child tokens only when they are recorded as disjoint.

    Returns None when overlap is unknown/overlapping, or when either side is missing.
    """
    if snap.child_overlap != ChildOverlap.DISJOINT:
        return None
    if snap.child_tokens is None:
        return None
    return add_token_counts(snap.tokens, snap.child_tokens)


def add_costs(a: CostAmount | None, b: CostAmount | None) -> CostAmount | None:
    if a is None or b is None or a.amount is None or b.amount is None:
        return None
    if a.currency != b.currency:
        return None
    kind = a.kind if a.kind == b.kind else CostKind.UNKNOWN
    return CostAmount(amount=a.amount + b.amount, currency=a.currency, kind=kind)


def _snapshot_key(snap: UsageSnapshot) -> tuple[str, str, str, str]:
    q = snap.query
    return (
        q.execution_id or "",
        q.execution_type or "",
        snap.scope.value,
        snap.snapshot_id or "",
    )


def dedupe_snapshots(snaps: list[UsageSnapshot]) -> list[UsageSnapshot]:
    """Keep the last snapshot per (execution, type, scope, snapshot_id).

    Empty identity (all key parts blank) is kept as distinct events in order, except
    exact duplicates of the same object dump with the same collected_at.
    """
    out: list[UsageSnapshot] = []
    index: dict[tuple[str, str, str, str], int] = {}
    seen_blank: set[str] = set()
    for s in snaps:
        key = _snapshot_key(s)
        if key == ("", "", s.scope.value, ""):
            marker = s.model_dump_json()
            if marker in seen_blank:
                continue
            seen_blank.add(marker)
            out.append(s)
            continue
        if key in index:
            out[index[key]] = s
        else:
            index[key] = len(out)
            out.append(s)
    return out


def merge_completeness(values: list[Completeness]) -> Completeness:
    if not values:
        return Completeness.UNKNOWN
    kinds = set(values)
    if kinds == {Completeness.COMPLETE}:
        return Completeness.COMPLETE
    if Completeness.PARTIAL in kinds:
        return Completeness.PARTIAL
    return Completeness.UNKNOWN


def sum_snapshots(
    snaps: list[UsageSnapshot], *, require_disjoint_children: bool = True
) -> UsageSnapshot | None:
    """Sum non-overlapping snapshots. Refuses if any snapshot's children may overlap.

    Duplicate (execution, type, scope, id) events are collapsed first. Empty input -> None.
    """
    snaps = dedupe_snapshots(snaps)
    if not snaps:
        return None
    if require_disjoint_children:
        for s in snaps:
            if s.child_tokens is not None and s.child_overlap != ChildOverlap.DISJOINT:
                return None
    tokens = snaps[0].tokens
    cost = snaps[0].cost
    for s in snaps[1:]:
        tokens = add_token_counts(tokens, s.tokens)
        cost = add_costs(cost, s.cost)
    sources = {s.source for s in snaps}
    source = next(iter(sources)) if len(sources) == 1 else UsageSource.MIXED
    # Wall clocks overlap under parallelism; never sum elapsed across snapshots.
    elapsed = snaps[0].elapsed_seconds if len(snaps) == 1 else None
    return UsageSnapshot(
        scope=snaps[0].scope,
        source=source,
        completeness=merge_completeness([s.completeness for s in snaps]),
        includes_children=None
        if any(s.includes_children is None for s in snaps)
        else all(bool(s.includes_children) for s in snaps),
        child_overlap=ChildOverlap.UNKNOWN
        if len({s.child_overlap for s in snaps}) != 1
        else snaps[0].child_overlap,
        elapsed_seconds=elapsed,
        tokens=tokens,
        cost=cost,
        notes="sum of snapshot tokens/cost; elapsed is kept only for a single snapshot",
    )


def _receipt_status(snap: UsageSnapshot) -> ExecutionUsageStatus:
    tokens = token_subtotal(snap.tokens)
    usd = snap.cost.amount if snap.cost is not None else None
    if tokens is None and usd is None:
        return ExecutionUsageStatus.MISSING
    if (tokens or 0) == 0 and (usd or 0) == 0:
        return ExecutionUsageStatus.ZERO_REPORTED
    return ExecutionUsageStatus.REPORTED


def _latest_supplement(found: list[UsageSupplement]) -> UsageSupplement:
    # A confirmed read is never displaced by a later unverified one.
    confirmed = [x for x in found if x.presence != EventPresence.UNVERIFIED]
    return max(confirmed or found, key=lambda x: datetime.fromisoformat(x.read_at))


def reconcile_execution_usage(
    receipt: list[UsageSnapshot],
    supplements: list[UsageSupplement],
    expected: list[str] = (),
) -> list[ReconciledExecution]:
    """One entry per execution_id across a session receipt and late replica supplements.

    The receipt is never re-collected. A confirmed_present supplement replaces a receipt
    snapshot that is not complete; an unverified supplement changes nothing it covers. Zero
    reports and missing executions keep those statuses; only ``reported`` entries are summed.
    """
    by_receipt: dict[str, UsageSnapshot] = {}
    for snap in dedupe_snapshots(receipt):
        eid = snap.query.execution_id
        if not eid:
            raise ValueError("receipt snapshot has no execution_id")
        if eid in by_receipt:
            raise ValueError(f"execution {eid} appears more than once in the receipt")
        by_receipt[eid] = snap
    by_supplement: dict[str, list[UsageSupplement]] = {}
    for x in supplements:
        by_supplement.setdefault(x.execution_id, []).append(x)

    out = []
    for eid in dict.fromkeys([*expected, *by_receipt, *by_supplement]):
        snap = by_receipt.get(eid)
        status = _receipt_status(snap) if snap is not None else ExecutionUsageStatus.MISSING
        entry = ReconciledExecution(
            execution_id=eid,
            status=status,
            origin="receipt" if snap is not None else None,
            turn=snap.turn if snap is not None else TurnAttribution(),
            snapshot=snap,
        )
        late = _latest_supplement(by_supplement[eid]) if eid in by_supplement else None
        if late is None or late.presence == EventPresence.UNVERIFIED:
            if late is not None and snap is None:
                entry.status = ExecutionUsageStatus.UNRESOLVED
        elif late.presence == EventPresence.CONFIRMED_ABSENT:
            if status == ExecutionUsageStatus.REPORTED:
                raise ValueError(f"execution {eid}: receipt reports usage, supplement absent")
            entry.status, entry.origin = ExecutionUsageStatus.CONFIRMED_ABSENT, "supplement"
        elif not (
            status == ExecutionUsageStatus.REPORTED and snap.completeness == Completeness.COMPLETE
        ):
            entry.status, entry.origin = ExecutionUsageStatus.REPORTED, "supplement"
            entry.snapshot = late.snapshot
            if snap is None:
                entry.turn = late.snapshot.turn
        out.append(entry)
    return out


def reconciled_total(entries: list[ReconciledExecution]) -> UsageSnapshot | None:
    """Sum reported executions once each; any unresolved, zero-reported or missing one
    keeps the total below complete.

    Returns None for several executions unless each records ``includes_children=False``,
    because a parent total may already contain a child execution listed beside it.
    """
    reported = [e.snapshot for e in entries if e.status == ExecutionUsageStatus.REPORTED]
    if len(reported) > 1 and any(s.includes_children is not False for s in reported):
        return None
    total = sum_snapshots(reported)
    settled = {ExecutionUsageStatus.REPORTED, ExecutionUsageStatus.CONFIRMED_ABSENT}
    gaps = any(e.status not in settled for e in entries)
    if total is not None and gaps and total.completeness == Completeness.COMPLETE:
        total = total.model_copy(update={"completeness": Completeness.PARTIAL})
    return total
