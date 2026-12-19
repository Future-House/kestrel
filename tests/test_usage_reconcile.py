from __future__ import annotations

import pytest
from pydantic import ValidationError

from kestrel.models.usage import (
    Completeness,
    EventPresence,
    ExecutionUsageStatus,
    TokenCounts,
    TurnAttribution,
    TurnBoundary,
    UsageQuery,
    UsageScope,
    UsageSnapshot,
    UsageSource,
    UsageSupplement,
)
from kestrel.usage import reconcile_execution_usage, reconciled_total

E1, E2 = "00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-000000000002"


def _snap(eid: str, tokens: int | None, **kw) -> UsageSnapshot:
    kw.setdefault("completeness", Completeness.COMPLETE)
    kw.setdefault("includes_children", False)
    return UsageSnapshot(
        scope=UsageScope.EXECUTION,
        source=UsageSource.SQL,
        query=UsageQuery(execution_id=eid, execution_type="session"),
        tokens=TokenCounts(input=tokens, output=0 if tokens is not None else None),
        **kw,
    )


def _supp(eid: str, presence: EventPresence, snap=None, evidence=None, at="2026-12-18T00:00:00Z"):
    return UsageSupplement(
        execution_id=eid,
        read_at=at,
        query_scope=UsageQuery(execution_id=eid, execution_type="session"),
        presence=presence,
        snapshot=snap,
        absence_evidence=evidence,
    )


def test_receipt_and_supplement_for_one_execution_count_once_across_reruns():
    receipt = [_snap(E1, 100, snapshot_id="receipt", completeness=Completeness.PARTIAL)]
    late = _supp(E1, EventPresence.CONFIRMED_PRESENT, _snap(E1, 120, snapshot_id="late"))
    once = reconcile_execution_usage(receipt, [late])
    rerun = reconcile_execution_usage(receipt, [late, late])
    for entries in (once, rerun):
        assert [(e.execution_id, e.origin) for e in entries] == [(E1, "supplement")]
        assert reconciled_total(entries).tokens.input == 120


def test_duplicate_execution_in_receipt_is_rejected():
    with pytest.raises(ValueError, match="more than once"):
        reconcile_execution_usage(
            [_snap(E1, 1, snapshot_id="a"), _snap(E1, 2, snapshot_id="b")], []
        )


def test_turn_attribution_defaults_to_unknown_and_is_kept_when_recorded():
    assert _snap(E1, 5).turn == TurnAttribution()
    assert TurnAttribution().boundary == TurnBoundary.UNKNOWN
    first = _snap(E1, 5, turn=TurnAttribution(boundary=TurnBoundary.FIRST_TURN))
    [entry] = reconcile_execution_usage([first], [])
    assert entry.turn.boundary == TurnBoundary.FIRST_TURN
    [entry] = reconcile_execution_usage([_snap(E1, 5)], [])
    assert entry.turn.boundary == TurnBoundary.UNKNOWN
    with pytest.raises(ValidationError):
        TurnAttribution(boundary=TurnBoundary.FIXED_ROUND)
    with pytest.raises(ValidationError):
        TurnAttribution(boundary=TurnBoundary.WHOLE_SESSION, turn_index=2)
    assert TurnAttribution(boundary=TurnBoundary.FIXED_ROUND, turn_index=2).turn_index == 2


def test_supplement_presence_states():
    present = _supp(E1, EventPresence.CONFIRMED_PRESENT, _snap(E1, 7))
    absent = _supp(E2, EventPresence.CONFIRMED_ABSENT, evidence="session ended before window")
    entries = reconcile_execution_usage([], [present, absent])
    assert [e.status for e in entries] == [
        ExecutionUsageStatus.REPORTED,
        ExecutionUsageStatus.CONFIRMED_ABSENT,
    ]
    total = reconciled_total(entries)
    assert total.tokens.input == 7 and total.completeness == Completeness.COMPLETE
    with pytest.raises(ValidationError):
        _supp(E2, EventPresence.CONFIRMED_ABSENT)  # absence needs evidence
    with pytest.raises(ValidationError):
        _supp(E1, EventPresence.UNVERIFIED, _snap(E1, 0))
    with pytest.raises(ValueError, match="supplement absent"):
        reconcile_execution_usage([_snap(E2, 3)], [absent])


def test_unverified_zero_stays_unresolved_and_does_not_raise_completeness():
    unverified = _supp(E2, EventPresence.UNVERIFIED)
    entries = reconcile_execution_usage([_snap(E1, 4)], [unverified])
    assert [e.status for e in entries] == [
        ExecutionUsageStatus.REPORTED,
        ExecutionUsageStatus.UNRESOLVED,
    ]
    assert entries[1].snapshot is None
    assert reconciled_total(entries).completeness == Completeness.PARTIAL
    # A later unverified read does not displace an earlier confirmation.
    confirmed = _supp(E2, EventPresence.CONFIRMED_PRESENT, _snap(E2, 2), at="2026-12-18T00:00:00Z")
    later = _supp(E2, EventPresence.UNVERIFIED, at="2026-12-19T00:00:00Z")
    [entry] = reconcile_execution_usage([], [confirmed, later])
    assert entry.status == ExecutionUsageStatus.REPORTED


def test_zero_reported_stays_distinct_from_missing_across_reruns():
    receipt = [_snap(E1, 0), _snap(E2, None, completeness=Completeness.UNKNOWN)]
    first = reconcile_execution_usage(receipt, [], expected=[E1, E2, "e3"])
    rerun = reconcile_execution_usage(
        receipt, [_supp(E1, EventPresence.UNVERIFIED)], expected=[E1, E2, "e3"]
    )
    for entries in (first, rerun):
        assert [e.status for e in entries] == [
            ExecutionUsageStatus.ZERO_REPORTED,
            ExecutionUsageStatus.MISSING,
            ExecutionUsageStatus.MISSING,
        ]
        assert reconciled_total(entries) is None


def test_total_refuses_executions_that_may_contain_each_other():
    late = _supp(E2, EventPresence.CONFIRMED_PRESENT, _snap(E2, 2))
    disjoint = reconcile_execution_usage([_snap(E1, 3)], [late])
    assert reconciled_total(disjoint).tokens.input == 5
    session = _snap(E1, 3, includes_children=None)
    assert reconciled_total(reconcile_execution_usage([session], [late])) is None
