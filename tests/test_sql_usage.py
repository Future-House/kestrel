from __future__ import annotations

import json
import sys
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.execution.runner import run_artifact
from kestrel.integrations import sql_usage
from kestrel.integrations.sql_usage import SqlUsageCollector, SqlUsageError, SqlUsageEvent
from kestrel.models.usage import ChildOverlap, Completeness, UsageQuery, UsageSource
from tests.test_edison_aut import FakeEdison, _agent, _artifact
from tests.test_kosmos_logs import SESSION, FakeKosmos, kosmos_test_artifact
from tests.test_kosmos_logs import _agent as _kosmos_agent

DSN = "postgresql://reader:test-secret@127.0.0.1:5434/usage"
EXECUTION = "11111111-1111-1111-1111-111111111111"
CHILD = "22222222-2222-2222-2222-222222222222"
START = datetime(2026, 1, 1, tzinfo=UTC)


class FakeReader:
    def __init__(self, *events: SqlUsageEvent):
        self.events = list(events)
        self.calls = []

    def read_events(self, execution_id, execution_type, *, limit):
        self.calls.append((execution_id, execution_type, limit))
        return self.events[:limit]


def event(model="a", n_in=4, n_out=1, acu="2", usd="0.50", second=0, duration=10):
    start = START + timedelta(seconds=second)
    return SqlUsageEvent(
        model,
        n_in,
        n_out,
        Decimal(acu) if acu is not None else None,
        Decimal(usd) if usd is not None else None,
        start,
        start + timedelta(seconds=duration),
    )


def test_sql_usage_records_model_totals_and_efficiency():
    reader = FakeReader(event(), event("b", 10, 5, "6", "1.50", 60, 60))
    snap = SqlUsageCollector(reader).collect(UsageQuery(execution_id=EXECUTION))
    assert reader.calls == [(EXECUTION, "TRAJECTORY", 10_001)]
    assert snap.source == UsageSource.SQL
    assert snap.completeness == Completeness.COMPLETE
    assert snap.child_overlap == ChildOverlap.UNKNOWN
    assert snap.includes_children is False
    assert (snap.tokens.input, snap.tokens.output, snap.tokens.total) == (14, 6, 20)
    assert snap.cost.amount == 2
    assert snap.extra["amount_acu"] == 8
    assert snap.extra["amount_acu_by_model"] == {"a": 2, "b": 6}
    assert [(m.model, m.tokens.input, m.cost.amount) for m in snap.by_model] == [
        ("a", 4, 0.5),
        ("b", 10, 1.5),
    ]
    assert snap.extra["efficiency"] == {
        "tokens_per_minute": 10,
        "peak_tpm_utc_start_minute": 15,
        "usd_per_llm_event": 1,
        "acu_per_llm_event": 4,
        "mean_llm_event_latency_s": 35,
        "output_input_ratio": 6 / 14,
        "token_share_by_model": {"a": 0.25, "b": 0.75},
    }


def test_nulls_remain_unknown_and_partial_sums_remain_observed():
    reader = FakeReader(event(None, None, 1, None, None), event(n_in=None, n_out=None, acu=None))
    snap = SqlUsageCollector(reader).collect(UsageQuery(execution_id=EXECUTION))
    assert snap.completeness == Completeness.PARTIAL
    assert snap.extra["null_events"] == {
        "input_tokens": 2,
        "output_tokens": 1,
        "amount_acu": 2,
        "amount_usd": 1,
    }
    assert snap.tokens.input is None and snap.tokens.output == 1 and snap.tokens.total is None
    assert snap.cost.amount == 0.5 and snap.extra["amount_acu"] is None
    assert snap.extra["efficiency"]["usd_per_llm_event"] is None
    assert snap.extra["efficiency"]["tokens_per_minute"] is None


def test_empty_and_truncated_queries_are_not_complete(monkeypatch):
    query = UsageQuery(execution_id=EXECUTION, execution_type="session")
    reader = FakeReader()
    snap = SqlUsageCollector(reader).collect(query)
    assert reader.calls[0][1] == "SESSION"
    assert snap.completeness == Completeness.UNKNOWN and snap.cost.amount is None
    monkeypatch.setattr(sql_usage, "_EVENT_LIMIT", 1)
    snap = SqlUsageCollector(FakeReader(event(), event())).collect(query)
    assert snap.completeness == Completeness.PARTIAL and snap.extra["truncated"] is True
    assert snap.extra["efficiency"]["peak_tpm_utc_start_minute"] is None


def test_sql_can_trigger_existing_edison_soft_stop_without_adding_totals():
    fake = FakeEdison()
    reader = FakeReader(event(n_out=None))
    run = run_artifact(_artifact(), _agent(fake, usd_cap=0.1, sql_usage=SqlUsageCollector(reader)))
    assert fake.cancels == [EXECUTION]
    assert run.usage.cost.amount == 0.02
    sql = run.usage.extra["sql_usage"]
    assert sql["cost"]["amount"] == 0.5
    assert sql["extra"]["api_comparison"] == {
        "input_tokens": {"sql": 4, "api": 4, "diverges": False},
        "output_tokens": {"sql": None, "api": 1, "diverges": None},
        "amount_usd": {"sql": 0.5, "api": 0.02, "diverges": True},
    }
    assert all(eid == EXECUTION for eid, _, _ in reader.calls)


def test_kosmos_sql_compares_session_only_and_uses_existing_interrupt(tmp_path):
    fake = FakeKosmos()
    reader = FakeReader(event(usd="2.00"))
    agent = _kosmos_agent(fake, tmp_path, sql_usage=SqlUsageCollector(reader))
    run = run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="sql-cap")
    assert fake.interrupts == []
    assert run.usage.cost.amount < 1.0
    sql = run.usage.extra["sql_usage"]
    assert sql["extra"]["api_comparison"]["amount_usd"] == {
        "sql": 2.0,
        "api": 0.1,
        "diverges": True,
    }
    assert {(eid, kind) for eid, kind, _ in reader.calls} == {(SESSION, "SESSION")}


def test_replica_failure_does_not_block_api_watchdog():
    class FailedReader:
        def read_events(self, *args, **kwargs):
            raise SqlUsageError("SQL usage query failed.")

    fake = FakeEdison()
    run = run_artifact(
        _artifact(), _agent(fake, usd_cap=0.01, sql_usage=SqlUsageCollector(FailedReader()))
    )
    assert fake.cancels == [EXECUTION]
    assert run.usage.cost.amount == 0.02
    assert run.usage.extra["sql_usage"] is None


def test_no_dsn_is_a_safe_error(monkeypatch):
    monkeypatch.delenv(sql_usage.DSN_ENV, raising=False)
    with pytest.raises(SqlUsageError, match=sql_usage.DSN_ENV):
        SqlUsageCollector().collect(UsageQuery(execution_id=EXECUTION))


@pytest.mark.parametrize(
    ("kind", "dsn", "driver_error", "message"),
    [
        ("missing DSN", None, None, "Set KESTREL_SQL_DSN"),
        ("missing driver", DSN, None, "Install 'fhkestrel[sql]'"),
        ("malformed DSN", "postgresql://reader:test-secret@[", None, "Malformed KESTREL_SQL_DSN"),
        ("refused", DSN, "Connection refused", "Check the configured host, port, and listener"),
        (
            "proxy accepts then drops",
            DSN,
            "server closed the connection unexpectedly",
            "check the proxy logs for this attempt",
        ),
        ("login rejected", DSN, "rejected", "PostgreSQL login was rejected"),
        (
            "login rejected without SQLSTATE",
            DSN,
            'FATAL:  password authentication failed for user "reader"',
            "PostgreSQL login was rejected",
        ),
    ],
)
def test_cli_reports_safe_startup_errors(monkeypatch, kind, dsn, driver_error, message):
    class DriverError(RuntimeError):
        sqlstate = "28P01" if kind == "login rejected" else None

    def parse(value):
        if kind == "malformed DSN":
            raise DriverError(value)

    def connect(*_args, **_kwargs):
        assert driver_error is not None, "Invalid configuration should not connect."
        raise DriverError(f"connection failed ({dsn}): {driver_error}")

    driver = SimpleNamespace(
        Error=DriverError,
        conninfo=SimpleNamespace(conninfo_to_dict=parse),
        connect=connect,
        sql=SimpleNamespace(SQL=str, Literal=repr),
    )
    monkeypatch.setitem(sys.modules, "psycopg", None if kind == "missing driver" else driver)
    if dsn is None:
        monkeypatch.delenv(sql_usage.DSN_ENV, raising=False)
    else:
        monkeypatch.setenv(sql_usage.DSN_ENV, dsn)
    result = CliRunner().invoke(app, ["runs", "sql-usage", EXECUTION])
    assert result.exit_code == 1
    assert message in result.stderr
    assert "test-secret" not in result.output
    assert "application-default login" not in result.output
    if kind == "proxy accepts then drops":
        assert "cannot distinguish" in result.stderr
        assert "cloud authentication or authorization" in result.stderr


@pytest.fixture
def fake_postgres(monkeypatch):
    def install(execute):
        def connect(dsn, *, autocommit, connect_timeout):
            assert dsn == DSN and autocommit and connect_timeout == 5
            return nullcontext(SimpleNamespace(execute=execute))

        driver = SimpleNamespace(
            Error=RuntimeError,
            conninfo=SimpleNamespace(conninfo_to_dict=lambda _: {}),
            connect=connect,
            sql=SimpleNamespace(SQL=str, Literal=repr),
        )
        monkeypatch.setitem(sys.modules, "psycopg", driver)
        monkeypatch.setenv(sql_usage.DSN_ENV, DSN)

    return install


@pytest.mark.parametrize("status", [(True, True), (False, True), (True, False)])
def test_sql_usage_preflight_checks_replica_without_reading_events(fake_postgres, status):
    statements = []

    def execute(query):
        statements.append(query)
        assert "job_events" not in query
        if query.startswith("SELECT"):
            assert "pg_is_in_recovery()" in query and "transaction_read_only" in query
            return SimpleNamespace(fetchone=lambda: status)

    fake_postgres(execute)
    result = CliRunner().invoke(app, ["runs", "sql-usage-check"])
    assert statements[0] == "BEGIN TRANSACTION READ ONLY"
    if status == (True, True):
        assert result.exit_code == 0
        assert "PostgreSQL connection verified" in result.stdout
        assert statements[-1] == "ROLLBACK"
    else:
        assert result.exit_code == 1
        assert "requires recovery mode and a read-only transaction" in result.stderr


def test_query_failure_is_distinct_from_startup_failure(fake_postgres):
    def execute(query, params=None):
        if "job_events" in query:
            raise RuntimeError(f"query details: {DSN}")

    fake_postgres(execute)
    result = CliRunner().invoke(app, ["runs", "sql-usage", EXECUTION])
    assert result.exit_code == 1
    assert result.stderr.strip() == "SQL usage query failed after connecting to PostgreSQL."


def test_postgres_reader_bounds_parameterized_query_in_read_only_transaction(fake_postgres):
    commands = []

    def execute(query, params=None):
        commands.append((query.strip(), params))
        return SimpleNamespace(fetchall=list)

    fake_postgres(execute)
    assert sql_usage.PostgresUsageReader().read_events(EXECUTION, "SESSION", limit=10_001) == []
    assert commands[:2] == [
        ("BEGIN TRANSACTION READ ONLY", None),
        ("SET LOCAL statement_timeout = '45s'", None),
    ]
    query, bindings = commands[-2]
    assert "WHERE execution_id = %s AND execution_type = %s" in query
    assert "cost_component = 'LLM_USAGE'" in query and query.endswith("LIMIT %s")
    assert bindings == (EXECUTION, "SESSION", 10_001)
    assert commands[-1] == ("ROLLBACK", None)


def test_cli_queries_explicit_trace_ids_without_attributing_them(monkeypatch):
    reader = FakeReader(event())
    monkeypatch.setattr(sql_usage, "PostgresUsageReader", lambda: reader)
    result = CliRunner().invoke(
        app,
        [
            "runs",
            "sql-usage",
            EXECUTION,
            "--execution-type",
            "session",
            "--child-id",
            CHILD,
            "--child-id",
            CHILD,
        ],
    )
    assert result.exit_code == 0, result.output
    readout = json.loads(result.output)
    assert readout["child_overlap"] == "unknown" and readout["child_cost"] is None
    (child,) = readout["extra"]["child_trace"]
    assert child["query"]["execution_id"] == CHILD
    assert child["started_at"] == START.isoformat()
    assert [(eid, kind) for eid, kind, _ in reader.calls] == [
        (EXECUTION, "SESSION"),
        (CHILD, "TRAJECTORY"),
    ]


def test_replica_supplement_confirms_events_and_never_asserts_absence():
    from kestrel.integrations.sql_usage import replica_supplement
    from kestrel.models.usage import EventPresence

    eid = "00000000-0000-0000-0000-0000000000aa"
    query = UsageQuery(execution_id=eid, execution_type="session")
    found = replica_supplement(SqlUsageCollector(FakeReader(event())), query)
    assert found.presence == EventPresence.CONFIRMED_PRESENT
    assert found.source == "replica" and found.query_scope.execution_type == "session"
    assert found.snapshot.tokens.input == 4 and found.read_at == found.snapshot.collected_at
    empty = replica_supplement(SqlUsageCollector(FakeReader()), query)
    assert empty.presence == EventPresence.UNVERIFIED and empty.snapshot is None
