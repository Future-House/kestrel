"""Read posted Edison LLM usage for one execution at a time."""

from __future__ import annotations

import os
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from math import isclose
from typing import Protocol
from uuid import UUID

from kestrel.models.usage import (
    Completeness,
    CostAmount,
    CostKind,
    EventPresence,
    ModelBreakdown,
    TokenCounts,
    UsageQuery,
    UsageScope,
    UsageSnapshot,
    UsageSource,
    UsageSupplement,
)
from kestrel.usage.collect import UsageCollector
from kestrel.usage.watch import BudgetThresholds, WatchStatus, evaluate_budget

DSN_ENV = "KESTREL_SQL_DSN"
_EVENT_LIMIT = 10_000
_EVENT_SQL = """
SELECT metadata->>'model', input_token_count, completion_token_count,
       amount_acu, amount_usd, started_at::timestamptz, ended_at::timestamptz
FROM job_events
WHERE execution_id = %s AND execution_type = %s AND cost_component = 'LLM_USAGE'
LIMIT %s
"""
_COUNTERS = ("input_tokens", "output_tokens", "amount_acu", "amount_usd")


@dataclass(frozen=True)
class SqlUsageEvent:
    model: str | None
    input_tokens: int | None
    output_tokens: int | None
    amount_acu: Decimal | None
    amount_usd: Decimal | None
    started_at: datetime | None
    ended_at: datetime | None


class SqlUsageReader(Protocol):
    def read_events(
        self, execution_id: str, execution_type: str, *, limit: int
    ) -> list[SqlUsageEvent]: ...


class SqlUsageError(RuntimeError):
    """Safe to display; never includes connection details or driver error text."""


class SqlUsageStartupError(SqlUsageError):
    """The driver could not establish a session and did not identify the cause."""


class PostgresUsageReader:
    def __init__(self, *, statement_timeout_s: int = 45):
        if statement_timeout_s <= 0:
            raise ValueError("statement_timeout_s must be positive")
        self.statement_timeout_s = statement_timeout_s

    @contextmanager
    def _read_only_transaction(self):
        dsn = os.environ.get(DSN_ENV, "")
        if not dsn.strip():
            raise SqlUsageError(f"Set {DSN_ENV} to use SQL usage.")
        try:
            import psycopg
            from psycopg import conninfo, sql
        except ImportError:
            raise SqlUsageError("Install 'fhkestrel[sql]' to use SQL usage.") from None
        try:
            conninfo.conninfo_to_dict(dsn)
        except (psycopg.Error, ValueError):
            raise SqlUsageError(f"Malformed {DSN_ENV}; use a PostgreSQL URI or conninfo.") from None
        try:
            connection = psycopg.connect(dsn, autocommit=True, connect_timeout=5)
        except (psycopg.Error, ValueError) as exc:
            # libpq can report a startup failure without a SQLSTATE. Only recognize
            # explicit diagnostics; never display the driver message itself.
            sqlstate = getattr(exc, "sqlstate", None) or ""
            message = str(exc).lower()
            if (
                sqlstate.startswith("28")
                or "fatal:  password authentication failed for user " in message
            ):
                raise SqlUsageError(
                    "PostgreSQL login was rejected. Check the database account and access rules."
                ) from None
            if any(line.rstrip().endswith(": connection refused") for line in message.splitlines()):
                raise SqlUsageError(
                    "PostgreSQL connection refused. Check the configured host, port, and listener."
                ) from None
            raise SqlUsageStartupError(
                "Could not establish a PostgreSQL session. Check the endpoint and TLS settings."
            ) from None
        try:
            with connection as conn:
                conn.execute("BEGIN TRANSACTION READ ONLY")
                conn.execute(
                    sql.SQL("SET LOCAL statement_timeout = {}").format(
                        sql.Literal(f"{self.statement_timeout_s}s")
                    )
                )
                yield conn
                conn.execute("ROLLBACK")
        except (psycopg.Error, ValueError, KeyError):
            raise SqlUsageError("SQL usage query failed after connecting to PostgreSQL.") from None

    def check_replica(self) -> None:
        with self._read_only_transaction() as conn:
            status = conn.execute(
                "SELECT pg_is_in_recovery(), current_setting('transaction_read_only') = 'on'"
            ).fetchone()
        if status != (True, True):
            raise SqlUsageError(
                "SQL usage preflight requires recovery mode and a read-only transaction."
            )

    def read_events(
        self, execution_id: str, execution_type: str, *, limit: int
    ) -> list[SqlUsageEvent]:
        with self._read_only_transaction() as conn:
            conn.execute("SET LOCAL TIME ZONE 'UTC'")
            rows = conn.execute(_EVENT_SQL, (execution_id, execution_type, limit)).fetchall()
        return [SqlUsageEvent(*row) for row in rows]


def _totals(events: list[SqlUsageEvent]) -> tuple[TokenCounts, float | None, CostAmount]:
    def known_sum(name):
        values = [value for event in events if (value := getattr(event, name)) is not None]
        return sum(values) if values else None

    n_in, n_out, acu, usd = map(known_sum, _COUNTERS)
    return (
        TokenCounts(input=n_in, output=n_out),
        float(acu) if acu is not None else None,
        CostAmount(
            amount=usd,
            currency="USD",
            kind=CostKind.PROVIDER_OBSERVED,
            attribution_scope="requested_execution_llm_usage",
        ),
    )


def _ratio(numerator, denominator):
    return numerator / denominator if numerator is not None and denominator else None


class SqlUsageCollector:
    def __init__(self, reader: SqlUsageReader | None = None):
        self.reader = reader if reader is not None else PostgresUsageReader()

    def collect(self, query: UsageQuery) -> UsageSnapshot | None:
        if not query.execution_id:
            return None
        try:
            eid = str(UUID(query.execution_id))
        except ValueError:
            raise SqlUsageError("SQL usage requires an execution UUID.") from None
        etype = (query.execution_type or "trajectory").upper()
        if etype not in {"SESSION", "TRAJECTORY"}:
            raise SqlUsageError("SQL usage execution type must be session or trajectory.")
        events = self.reader.read_events(eid, etype, limit=_EVENT_LIMIT + 1)
        truncated = len(events) > _EVENT_LIMIT
        events = events[:_EVENT_LIMIT]
        n = len(events)
        nulls = {name: sum(getattr(e, name) is None for e in events) for name in _COUNTERS}
        tokens, acu, cost = _totals(events)
        missing = [name for name, count in nulls.items() if count or not n]
        token_fields_complete = bool(
            n and not truncated and not (nulls["input_tokens"] or nulls["output_tokens"])
        )
        total_tokens = tokens.input + tokens.output if token_fields_complete else None
        tokens.total = total_tokens

        starts = [e.started_at for e in events if e.started_at is not None]
        ends = [e.ended_at for e in events if e.ended_at is not None]
        started, ended = min(starts, default=None), max(ends, default=None)
        latencies = [
            (e.ended_at - e.started_at).total_seconds()
            for e in events
            if e.started_at is not None and e.ended_at is not None
        ]
        timed = n and not truncated and len(latencies) == n and min(latencies) >= 0
        elapsed = (ended - started).total_seconds() if timed else None
        minutes: Counter[datetime] = Counter()
        if total_tokens is not None and len(starts) == n:
            for e in events:
                minute = e.started_at.astimezone(UTC).replace(second=0, microsecond=0)
                minutes[minute] += e.input_tokens + e.output_tokens

        groups: dict[str, list[SqlUsageEvent]] = defaultdict(list)
        for e in events:
            groups[e.model or "(unknown)"].append(e)
        models, model_acu, model_share = [], {}, {}
        for model, group in sorted(groups.items()):
            mt, ma, mc = _totals(group)
            models.append(ModelBreakdown(model=model, provider="edison", tokens=mt, cost=mc))
            model_acu[model] = ma
            model_share[model] = (
                _ratio(mt.input + mt.output, total_tokens) if total_tokens else None
            )

        return UsageSnapshot(
            scope=UsageScope.EXECUTION,
            query=query.model_copy(
                update={"execution_id": eid, "execution_type": etype.lower(), "provider": "edison"}
            ),
            provider="edison",
            source=UsageSource.SQL,
            includes_children=False,
            completeness=(
                Completeness.UNKNOWN
                if not n
                else Completeness.PARTIAL
                if missing or truncated
                else Completeness.COMPLETE
            ),
            collected_at=datetime.now(UTC).isoformat(),
            started_at=started.isoformat() if started is not None else None,
            ended_at=ended.isoformat() if ended is not None else None,
            elapsed_seconds=elapsed,
            tokens=tokens,
            cost=cost,
            by_model=models,
            missing_fields=missing,
            notes=(
                "Posted LLM_USAGE events for the requested execution only. Completeness "
                "covers returned token and cost fields, not posting or billing. Partial "
                "sums omit nulls. Exact child linkage is unverified."
            ),
            extra={
                "llm_event_count": n,
                "truncated": truncated,
                "null_events": nulls,
                "amount_acu": acu,
                "amount_acu_by_model": model_acu,
                "efficiency": {
                    "tokens_per_minute": _ratio(total_tokens, elapsed / 60 if elapsed else None),
                    "peak_tpm_utc_start_minute": max(minutes.values(), default=None),
                    "usd_per_llm_event": _ratio(cost.amount, n)
                    if not truncated and not nulls["amount_usd"]
                    else None,
                    "acu_per_llm_event": _ratio(acu, n)
                    if not truncated and not nulls["amount_acu"]
                    else None,
                    "mean_llm_event_latency_s": sum(latencies) / n if timed else None,
                    "output_input_ratio": _ratio(tokens.output, tokens.input)
                    if token_fields_complete
                    else None,
                    "token_share_by_model": model_share,
                },
            },
        )


def replica_supplement(collector: SqlUsageCollector, query: UsageQuery) -> UsageSupplement:
    """Read one execution from the replica as a supplement to an earlier receipt.

    Events found give ``confirmed_present``. Zero events give ``unverified``: replica lag and
    unposted usage look the same, so this read never asserts ``confirmed_absent``.
    """
    snap = collector.collect(query)
    if snap is None:
        raise SqlUsageError("A replica supplement requires an execution UUID.")
    present = bool(snap.extra.get("llm_event_count"))
    return UsageSupplement(
        execution_id=snap.query.execution_id,
        read_at=snap.collected_at,
        query_scope=snap.query,
        presence=EventPresence.CONFIRMED_PRESENT if present else EventPresence.UNVERIFIED,
        snapshot=snap if present else None,
    )


def poll_sql_usage(
    collector: UsageCollector,
    query: UsageQuery,
    api: UsageSnapshot | None,
) -> UsageSnapshot | None:
    try:
        snap = collector.collect(query)
    except SqlUsageError:
        return None  # Keep the API watchdog running through replica failures.
    if snap is None or api is None:
        return snap
    comparable = bool(snap.extra.get("llm_event_count") and not snap.extra.get("truncated"))
    nulls = snap.extra.get("null_events", {})
    comparisons = {}
    for name, sql_value, api_value in (
        ("input_tokens", snap.tokens.input, api.tokens.input),
        ("output_tokens", snap.tokens.output, api.tokens.output),
        (
            "amount_usd",
            snap.cost.amount if snap.cost else None,
            api.cost.amount if api.cost else None,
        ),
    ):
        comparisons[name] = {
            "sql": sql_value,
            "api": api_value,
            "diverges": (
                not isclose(sql_value, api_value, rel_tol=0, abs_tol=1e-6)
                if comparable
                and not nulls.get(name)
                and sql_value is not None
                and api_value is not None
                else None
            ),
        }
    return snap.model_copy(update={"extra": {**snap.extra, "api_comparison": comparisons}})


def sql_usd_cap_tripped(snap: UsageSnapshot | None, cap: float | None) -> bool:
    return (
        cap is not None
        and evaluate_budget(snap, BudgetThresholds(max_usd=cap)).status
        == WatchStatus.STOP_REQUESTED
    )
