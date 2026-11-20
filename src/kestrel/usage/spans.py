"""Join AUT child spans to job-event usage. Unique by ``execution_id``.

USD is taken from usage rows only. ``subagent_*`` counters are ignored (they are the
tree remainder, not descendants, and sibling sessions overlap). Missing usage stays
``None``, never zero. A missing span is unlabeled, not $0.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from kestrel.models.child_span import (
    SPAN_COVERAGE_SCHEMA_VERSION,
    ChildSpan,
    RoleRollup,
    SpanCoverageReport,
    child_span_from_mapping,
)

_PARENT_TYPES = frozenset({"session", "SESSION"})


def _as_id(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "value"):
        value = value.value
    text = str(value).strip()
    return text or None


def _row_from_obj(obj: Any) -> dict[str, Any] | None:
    if obj is None:
        return None
    if isinstance(obj, dict):
        eid = _as_id(obj.get("execution_id"))
        if not eid:
            return None
        return {
            "execution_id": eid,
            "execution_type": _as_id(obj.get("execution_type")),
            "cost_usd": obj.get("cost_usd"),
            "agent": obj.get("agent"),
        }
    eid = _as_id(getattr(obj, "execution_id", None))
    if not eid:
        return None
    return {
        "execution_id": eid,
        "execution_type": _as_id(getattr(obj, "execution_type", None)),
        "cost_usd": getattr(obj, "cost_usd", None),
        "agent": getattr(obj, "agent", None),
    }


def iter_execution_rows(executions: Any) -> list[dict[str, Any]]:
    """Flatten job-event-like payloads to execution rows. Never reads ``subagent_*``."""
    if executions is None:
        return []
    blobs: list[Any] = list(executions) if isinstance(executions, (list, tuple)) else [executions]
    rows: list[dict[str, Any]] = []
    for blob in blobs:
        nested = None
        if isinstance(blob, dict) and "executions" in blob:
            nested = blob.get("executions")
        elif hasattr(blob, "executions"):
            nested = getattr(blob, "executions", None)
        if nested is not None:
            for item in nested or []:
                row = _row_from_obj(item)
                if row:
                    rows.append(row)
            continue
        row = _row_from_obj(blob)
        if row:
            rows.append(row)
    return rows


def unique_executions(executions: Any) -> dict[str, dict[str, Any]]:
    """First-seen row per ``execution_id``. Later duplicates (sibling sessions) are dropped."""
    out: dict[str, dict[str, Any]] = {}
    for row in iter_execution_rows(executions):
        eid = row["execution_id"]
        if eid in out:
            continue
        out[eid] = row
    return out


def unique_known_usd(
    executions: Any, *, execution_ids: Iterable[str] | None = None
) -> float:
    """Sum unique-by-``execution_id`` ``cost_usd``. Omits missing rows; ignores ``subagent_*``.

    When ``execution_ids`` is set, only those rows count (this session plus this-project
    children). The unfiltered sum includes sibling sessions that share a persona tree.
    Known posted USD above a cap is over budget even when some rows have not posted yet.
    All-zero mid-run sums are observed zeros, not proof the job is cheap.
    """
    allowed = None if execution_ids is None else {eid for eid in execution_ids if eid}
    total = 0.0
    for row in unique_executions(executions).values():
        if allowed is not None and row["execution_id"] not in allowed:
            continue
        usd = row.get("cost_usd")
        if usd is None:
            continue
        total += float(usd)
    return total


def unique_spans(spans: Iterable[ChildSpan | dict[str, Any]]) -> dict[str, ChildSpan]:
    """Last-wins per ``execution_id`` (later dispatch/update replaces an earlier unknown)."""
    out: dict[str, ChildSpan] = {}
    for item in spans:
        span = child_span_from_mapping(item)
        out[span.execution_id] = span
    return out


def _sum_usd(amounts: list[float | None]) -> float | None:
    if not amounts:
        return 0.0
    if any(a is None for a in amounts):
        return None
    return float(sum(amounts))  # type: ignore[arg-type]


def _is_parent_row(row: dict[str, Any], parent_ids: set[str]) -> bool:
    eid = row["execution_id"]
    if eid in parent_ids:
        return True
    etype = (row.get("execution_type") or "").lower()
    return etype in {t.lower() for t in _PARENT_TYPES}


def join_spans_to_usage(
    spans: Iterable[ChildSpan | dict[str, Any]] | None,
    executions: Any,
    *,
    parent_id: str | None = None,
) -> SpanCoverageReport:
    """Coverage of unique child usage rows by AUT spans.

    Parent session rows are excluded unless a span was explicitly emitted for them.
    Unlabeled children remain in the ``unknown`` role rollup and are not dropped.
    """
    by_id = unique_executions(executions)
    span_by_id = unique_spans(spans or [])
    parent_ids: set[str] = set()
    if parent_id:
        parent_ids.add(str(parent_id))
    for row in by_id.values():
        if (row.get("execution_type") or "").lower() == "session":
            parent_ids.add(row["execution_id"])

    child_ids: list[str] = []
    for eid, row in by_id.items():
        if _is_parent_row(row, parent_ids) and eid not in span_by_id:
            continue
        child_ids.append(eid)

    labeled_ids = [eid for eid in child_ids if eid in span_by_id]
    unlabeled_ids = [eid for eid in child_ids if eid not in span_by_id]

    def usd_of(eid: str) -> float | None:
        row = by_id.get(eid)
        if row is None:
            return None
        usd = row.get("cost_usd")
        if usd is None:
            return None
        return float(usd)

    usd_labeled = (
        _sum_usd([usd_of(eid) for eid in labeled_ids])
        if labeled_ids
        else (0.0 if child_ids else None)
    )
    usd_unlabeled = (
        _sum_usd([usd_of(eid) for eid in unlabeled_ids])
        if unlabeled_ids
        else (0.0 if child_ids else None)
    )
    # No usage rows at all: sums stay null even if spans exist.
    if not by_id:
        usd_labeled = None
        usd_unlabeled = None
        coverage = None
    elif usd_labeled is None or usd_unlabeled is None:
        coverage = None
    else:
        denom = usd_labeled + usd_unlabeled
        coverage = (usd_labeled / denom) if denom else None

    role_ids: dict[str, list[str]] = defaultdict(list)
    for eid in labeled_ids:
        role_ids[span_by_id[eid].role].append(eid)
    for eid in unlabeled_ids:
        role_ids["unknown"].append(eid)

    by_role = [
        RoleRollup(role=role, n=len(ids), usd=_sum_usd([usd_of(eid) for eid in ids]))
        for role, ids in sorted(role_ids.items())
    ]
    n_exec = len(child_ids)
    n_lab = len(labeled_ids)
    notes = (
        "Unique by execution_id. USD from usage rows only; subagent_* ignored. "
        "Missing span is unlabeled, not $0. Missing usage is null, not zero. "
        "Parent session rows excluded unless a span was emitted for them."
    )
    if not span_by_id and n_exec:
        notes += " Empty spans: coverage_usd is 0 when child USD is known."
    return SpanCoverageReport(
        schema_version=SPAN_COVERAGE_SCHEMA_VERSION,
        n_spans=len(span_by_id),
        n_executions=n_exec,
        n_labeled=n_lab,
        n_unlabeled=len(unlabeled_ids),
        usd_labeled=usd_labeled,
        usd_unlabeled=usd_unlabeled,
        coverage_usd=coverage,
        by_role=by_role,
        parent_ids=sorted(parent_ids),
        notes=notes,
    )


def coverage_manifest_counts(report: SpanCoverageReport) -> dict[str, Any]:
    """Redacted index for complete-log manifests: counts and USD, never query text."""
    roles = {row.role: row.n for row in report.by_role}
    named_roles = {role: n for role, n in roles.items() if role not in {"", "unknown"}}
    n_named = int(sum(named_roles.values()))
    n_unknown_role = int(roles.get("unknown", 0) + roles.get("", 0))
    return {
        "n_spans": report.n_spans,
        "n_executions": report.n_executions,
        "n_labeled": report.n_labeled,
        "n_unlabeled": report.n_unlabeled,
        "n_named": n_named,
        "n_unknown_role": n_unknown_role,
        "usd_labeled": report.usd_labeled,
        "usd_unlabeled": report.usd_unlabeled,
        "coverage_usd": report.coverage_usd,
        "roles": roles,
        "named_roles": named_roles,
        "by_role": [row.model_dump(mode="json") for row in report.by_role],
        "parent_ids": list(report.parent_ids),
        "named_role_pass": n_named >= 1,
    }
