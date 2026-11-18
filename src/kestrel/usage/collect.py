"""Deterministic usage collectors. No model is involved."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from kestrel.models.usage import UsageQuery, UsageSnapshot


@runtime_checkable
class UsageCollector(Protocol):
    """Observe an agent-under-test execution and return a structured snapshot.

    Implementations must be side-effect-free besides reading provider/client state.
    Returning None means usage was not available (not that usage was zero).
    """

    def collect(self, query: UsageQuery) -> UsageSnapshot | None: ...


@runtime_checkable
class CompleteLogCollector(Protocol):
    """Write the provider's complete raw log for one run to ``dest``.

    Implementations must not invent traces. Returning None is allowed; raising is not
    required. Kosmos writes JSON GETs under ``data/kosmos_logs/<run_id>/``.
    """

    def complete_log(self, dest: Path) -> None: ...


class NullUsageCollector:
    """Always reports usage unavailable."""

    def collect(self, query: UsageQuery) -> UsageSnapshot | None:
        return None


class StaticUsageCollector:
    """Offline tests and recorded fixtures: return canned snapshots by execution id."""

    def __init__(self, snapshots: dict[str, UsageSnapshot] | UsageSnapshot):
        if isinstance(snapshots, UsageSnapshot):
            self._by_id = {"": snapshots}
            self._default = snapshots
        else:
            self._by_id = dict(snapshots)
            self._default = None

    def collect(self, query: UsageQuery) -> UsageSnapshot | None:
        if query.execution_id and query.execution_id in self._by_id:
            return self._by_id[query.execution_id]
        if query.task_id and query.task_id in self._by_id:
            return self._by_id[query.task_id]
        return self._default
