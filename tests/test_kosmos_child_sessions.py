"""Unit tests for live linked child chat session discovery and deduplicated usage."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from kestrel.execution.runner import AgentIncomplete
from kestrel.integrations.kosmos import KosmosAgentUnderTest
from kestrel.integrations.kosmos_logs import (
    CAPTURE_SCHEMA,
    audit_child_session_ledger,
    child_session_activity_state,
    extract_linked_child_session_ids,
    harvest_kosmos_session,
    posted_session_and_project_usd,
)
from kestrel.integrations.kosmos_monitor import MONITOR_STATE_NAME, KosmosMonitor
from kestrel.models import TaskInput
from kestrel.usage.span_log import SPANS_FILENAME

PARENT_ID = "11111111-1111-4111-8111-111111111111"
PROJECT_ID = "22222222-2222-4222-8222-222222222222"
PERSONA_ID = "33333333-3333-4333-8333-333333333333"
CHILD_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
CHILD_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
SIBLING_OTHER = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
TRAJ_1 = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"


def _session_usage(
    execution_id: str,
    cost_usd: float | None,
    *,
    input_tokens: int = 100,
    output_tokens: int = 20,
    agent: str = "job-futurehouse-data-analysis-chat",
    extra_executions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    executions = [
        {
            "execution_id": execution_id,
            "execution_type": "session",
            "agent": agent,
            "cost_usd": cost_usd,
            "input_token_count": input_tokens,
            "completion_token_count": output_tokens,
        },
        *(extra_executions or []),
    ]
    return {
        "execution_id": execution_id,
        "execution_type": "session",
        "cost_usd": cost_usd,
        "input_token_count": input_tokens,
        "completion_token_count": output_tokens,
        "subagent_cost_usd": 99.0,
        "subagent_input_token_count": 99999,
        "subagent_completion_token_count": 9999,
        "executions": executions,
    }


def _conv_with_child_handles(child_ids: list[str]) -> dict[str, Any]:
    lines = [f"Returned handle: 'chat:{cid}'" for cid in child_ids]
    return {
        "session_id": PARENT_ID,
        "messages": [
            {"role": "user", "content": "Run analysis"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "function": {"name": "run_cell", "arguments": "{}"},
                    }
                ],
            },
            {
                "role": "tool",
                "name": "run_cell",
                "tool_call_id": "call_1",
                "content": "\n".join(lines),
            },
        ],
    }


class FakeKosmosClient:
    """Offline fake Edison client supporting trajectories, child sessions, and error injection."""

    def __init__(
        self,
        *,
        tasks: list[dict[str, Any]] | None = None,
        sessions: list[dict[str, Any]] | None = None,
        enable_list_sessions: bool = False,
        usages: dict[str, Any] | None = None,
        usage_failures: dict[str, list[Exception]] | None = None,
        conversation: dict[str, Any] | None = None,
    ) -> None:
        self._tasks = list(tasks or [])
        self._sessions = list(sessions or [])
        self._usages = dict(usages or {})
        self._usage_failures = {k: list(v) for k, v in (usage_failures or {}).items()}
        self._conversation = conversation or {"session_id": PARENT_ID, "messages": []}
        self.usage_calls: list[tuple[str, str]] = []
        self.list_sessions_calls: list[str] = []
        if enable_list_sessions:
            self.list_sessions = self._list_sessions

    def create_project(self, **_kwargs: Any) -> str:
        return PROJECT_ID

    def send_chat_message(self, **_kwargs: Any) -> dict[str, Any]:
        return {"session_id": PARENT_ID, "status": "queued"}

    def get_session(self, session_id: Any) -> list[dict[str, Any]]:
        return [{"id": str(session_id), "type": "conversation"}]

    def get_conversation(self, _session_id: Any, **_kwargs: Any) -> dict[str, Any]:
        return self._conversation

    def get_chat_sandbox_claim(self, _session_id: Any) -> dict[str, Any] | None:
        return None

    def get_tasks(self, *, project_id: Any = None, **_kwargs: Any) -> list[dict[str, Any]]:
        return [
            row
            for row in self._tasks
            if row.get("project_id") in (None, str(project_id))
        ]

    def _list_sessions(self, *, project_id: Any = None, **_kwargs: Any) -> list[dict[str, Any]]:
        self.list_sessions_calls.append(str(project_id))
        return list(self._sessions)

    def get_task(self, task_id: Any, **_kwargs: Any) -> dict[str, Any]:
        for row in self._tasks:
            if row.get("id") == str(task_id):
                return row
        return {"id": str(task_id), "project_id": PROJECT_ID, "status": "success"}

    def list_files(self, _task_id: Any) -> list[Any]:
        return []

    def search_data_storage(self, **_kwargs: Any) -> list[Any]:
        return []

    def list_discoveries_for_project(self, _project_id: Any) -> list[Any]:
        return []

    def get_job_event_usage(self, execution_id: Any, execution_type: Any) -> Any:
        eid = str(execution_id)
        etype = getattr(execution_type, "value", str(execution_type))
        self.usage_calls.append((eid, etype))
        queue = self._usage_failures.get(eid)
        if queue:
            raise queue.pop(0)
        return self._usages.get(eid)


def test_extract_linked_child_session_ids_handles_paths_and_deduplicates() -> None:
    conv = {
        "session_id": PARENT_ID,
        "messages": [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "tc1",
                        "function": {
                            "name": "delegate",
                            "arguments": json.dumps(
                                {
                                    "child_session_id": CHILD_A.upper(),
                                    "session_id": PARENT_ID,
                                }
                            ),
                        },
                    }
                ],
            },
            {
                "role": "tool",
                "name": "run_cell",
                "tool_call_id": "tc1",
                "content": (
                    f"Returned handle: 'chat:{CHILD_A}'\n"
                    f"PosixPath('/workspace/projects/{PROJECT_ID}/subagents/{CHILD_B}')\n"
                    f'{{"worker_session_id": "{CHILD_B}", "other_id": "{SIBLING_OTHER}"}}'
                ),
            },
        ],
    }

    found = extract_linked_child_session_ids(conv, parent_session_id=PARENT_ID)
    assert found == [CHILD_A, CHILD_B]


def test_posted_spend_trajectory_only_vs_child_session_only_vs_mixed() -> None:
    parent_with_traj = _session_usage(
        PARENT_ID,
        2.0,
        extra_executions=[
            {
                "execution_id": TRAJ_1,
                "execution_type": "trajectory",
                "agent": "job-futurehouse-data-analysis-heron",
                "cost_usd": 1.25,
            }
        ],
    )
    traj_only = posted_session_and_project_usd(
        parent_with_traj,
        session_id=PARENT_ID,
        project_child_ids=[TRAJ_1],
    )
    assert traj_only["posted_session_usd"] == pytest.approx(2.0)
    assert traj_only["posted_project_trajectories_usd"] == pytest.approx(1.25)
    assert traj_only["posted_child_sessions_usd"] == pytest.approx(0.0)
    assert traj_only["posted_project_children_usd"] == pytest.approx(1.25)
    assert traj_only["posted_total_usd"] == pytest.approx(3.25)
    assert traj_only["child_sessions_usage_complete"] is True

    parent_no_traj = _session_usage(PARENT_ID, 2.0)
    child_only = posted_session_and_project_usd(
        parent_no_traj,
        session_id=PARENT_ID,
        project_child_ids=[],
        child_session_ids=[CHILD_A, CHILD_B],
        child_session_usages={
            CHILD_A: _session_usage(CHILD_A, 0.25),
            CHILD_B: _session_usage(CHILD_B, 0.10),
        },
    )
    assert child_only["posted_project_trajectories_usd"] == pytest.approx(0.0)
    assert child_only["posted_child_sessions_usd"] == pytest.approx(0.35)
    assert child_only["posted_project_children_usd"] == pytest.approx(0.35)
    assert child_only["posted_total_usd"] == pytest.approx(2.35)
    assert child_only["unposted_child_session_ids"] == []
    assert child_only["child_sessions_usage_complete"] is True

    mixed = posted_session_and_project_usd(
        parent_with_traj,
        session_id=PARENT_ID,
        project_child_ids=[TRAJ_1],
        child_session_ids=[CHILD_A],
        child_session_usages={CHILD_A: _session_usage(CHILD_A, 0.35)},
    )
    assert mixed["posted_project_trajectories_usd"] == pytest.approx(1.25)
    assert mixed["posted_child_sessions_usd"] == pytest.approx(0.35)
    assert mixed["posted_project_children_usd"] == pytest.approx(1.60)
    assert mixed["posted_total_usd"] == pytest.approx(3.60)


def test_posted_spend_deduplicates_against_parent_usage_and_excludes_siblings() -> None:
    parent_usage = _session_usage(
        PARENT_ID,
        4.0,
        extra_executions=[
            {
                "execution_id": CHILD_A,
                "execution_type": "session",
                "agent": "job-futurehouse-data-analysis-chat",
                "cost_usd": 0.50,
            },
            {
                "execution_id": TRAJ_1,
                "execution_type": "trajectory",
                "agent": "job-futurehouse-data-analysis-heron",
                "cost_usd": 1.00,
            },
        ],
    )
    # Child A's usage response also includes a sibling persona-tree session that must be ignored.
    child_a_usage = _session_usage(
        CHILD_A,
        0.50,
        extra_executions=[
            {
                "execution_id": SIBLING_OTHER,
                "execution_type": "session",
                "agent": "job-futurehouse-data-analysis-chat",
                "cost_usd": 77.0,
            }
        ],
    )
    spend = posted_session_and_project_usd(
        parent_usage,
        session_id=PARENT_ID,
        project_child_ids=[TRAJ_1, PARENT_ID],
        child_session_ids=[PARENT_ID, TRAJ_1, CHILD_A, CHILD_A],
        child_session_usages={CHILD_A: child_a_usage},
    )
    assert spend["posted_session_usd"] == pytest.approx(4.0)
    assert spend["posted_project_trajectories_usd"] == pytest.approx(1.0)
    assert spend["posted_child_sessions_usd"] == pytest.approx(0.5)
    assert spend["posted_project_children_usd"] == pytest.approx(1.5)
    assert spend["posted_total_usd"] == pytest.approx(5.5)


def test_transient_usage_read_error_marks_missing_rather_than_zero(tmp_path: Path) -> None:
    now = [0.0]

    def monotonic() -> float:
        return now[0]

    client = FakeKosmosClient(
        usages={
            PARENT_ID: _session_usage(PARENT_ID, 3.0),
            CHILD_A: _session_usage(CHILD_A, 0.40),
        },
        usage_failures={
            CHILD_A: [RuntimeError("503 temporary outage")],
            CHILD_B: [RuntimeError("503 still down"), RuntimeError("503 still down")],
        },
        conversation=_conv_with_child_handles([CHILD_A, CHILD_B]),
    )
    log_dir = tmp_path / "run"
    aut = KosmosAgentUnderTest(
        client=client,
        persona_id=PERSONA_ID,
        project_id=PROJECT_ID,
        complete_log_dir=log_dir,
        child_usage_poll_interval_s=10.0,
        monotonic=monotonic,
    )
    aut.last_session_id = PARENT_ID
    aut.usage_query = aut.usage_query.model_copy(update={"execution_id": PARENT_ID})
    aut._watchdog_state = {
        "schema_version": "kestrel.kosmos_monitor/v1",
        "session_id": PARENT_ID,
        "project_id": PROJECT_ID,
    }
    aut._discover_transcript_child_sessions(client._conversation)

    # First poll: both child usage reads fail -> child USD must be None (not 0.0).
    aut._refresh_usage([])
    state1 = json.loads((log_dir / MONITOR_STATE_NAME).read_text(encoding="utf-8"))
    assert state1["linked_child_session_ids"] == [CHILD_A, CHILD_B]
    assert state1["spend"]["posted_child_sessions_usd"] is None
    assert state1["spend"]["posted_project_children_usd"] is None
    assert state1["spend"]["unposted_child_session_ids"] == []
    assert state1["spend"]["unresolved_child_session_lookups"] == {
        CHILD_A: "get_job_event_usage_error", CHILD_B: "get_job_event_usage_error",
    }
    assert state1["spend"]["child_sessions_usage_complete"] is False
    assert set(state1["spend"]["child_session_usage_errors"]) == {CHILD_A, CHILD_B}
    assert aut.last_usage is not None
    assert aut.last_usage.child_cost is None
    assert aut.last_usage.extra["unresolved_child_session_lookups"] == (
        state1["spend"]["unresolved_child_session_lookups"]
    )

    # Advance past poll interval: CHILD_A recovers, CHILD_B stays failed.
    now[0] = 15.0
    aut._refresh_usage([])
    state2 = json.loads((log_dir / MONITOR_STATE_NAME).read_text(encoding="utf-8"))
    assert state2["spend"]["posted_child_sessions_usd"] == pytest.approx(0.40)
    assert state2["spend"]["posted_project_children_usd"] == pytest.approx(0.40)
    assert state2["spend"]["posted_total_usd"] == pytest.approx(3.40)
    assert state2["spend"]["unposted_child_session_ids"] == []
    assert state2["spend"]["unresolved_child_session_lookups"] == {
        CHILD_B: "get_job_event_usage_error",
    }
    assert state2["spend"]["child_sessions_usage_complete"] is False
    assert list(state2["spend"]["child_session_usage_errors"]) == [CHILD_B]
    assert aut.last_usage is not None
    assert aut.last_usage.cost is not None
    assert aut.last_usage.cost.amount == pytest.approx(3.40)
    assert aut.last_usage.child_cost is not None
    assert aut.last_usage.child_cost.amount == pytest.approx(0.40)


def test_live_polling_discovers_project_and_transcript_sessions_and_persists_spans(
    tmp_path: Path,
) -> None:
    now = [0.0]

    def monotonic() -> float:
        return now[0]

    def sleep(dt: float) -> None:
        now[0] += dt

    client = FakeKosmosClient(
        tasks=[],
        sessions=[
            {"session_id": PARENT_ID, "project_id": PROJECT_ID, "status": "running"},
            {"session_id": CHILD_A, "project_id": PROJECT_ID, "status": "running"},
            {"session_id": SIBLING_OTHER, "project_id": "other-project", "status": "running"},
        ],
        enable_list_sessions=True,
        usages={
            PARENT_ID: _session_usage(PARENT_ID, 5.0),
            CHILD_A: _session_usage(CHILD_A, 0.25),
            CHILD_B: _session_usage(CHILD_B, 0.75),
        },
        conversation=_conv_with_child_handles([CHILD_A, CHILD_B]),
    )
    log_dir = tmp_path / "kosmos_run"
    aut = KosmosAgentUnderTest(
        client=client,
        persona_id=PERSONA_ID,
        project_id=PROJECT_ID,
        complete_log_dir=log_dir,
        timeout_s=2.0,
        poll_interval_s=2.0,
        usage_post_timeout_s=0.0,
        monotonic=monotonic,
        sleep=sleep,
    )
    with pytest.raises(AgentIncomplete):
        aut.run(TaskInput(task_id="t1", prompt="Run"))

    monitor = json.loads((log_dir / MONITOR_STATE_NAME).read_text(encoding="utf-8"))
    assert monitor["project_child_ids"] == []
    assert monitor["linked_child_session_ids"] == [CHILD_A, CHILD_B]
    assert monitor["spend"]["posted_session_usd"] == pytest.approx(5.0)
    assert monitor["spend"]["posted_project_trajectories_usd"] == pytest.approx(0.0)
    assert monitor["spend"]["posted_child_sessions_usd"] == pytest.approx(1.0)
    assert monitor["spend"]["posted_project_children_usd"] == pytest.approx(1.0)
    assert monitor["spend"]["posted_total_usd"] == pytest.approx(6.0)

    # spans.jsonl must contain CHILD_A and CHILD_B without duplicates.
    span_lines = [
        json.loads(line)
        for line in (log_dir / SPANS_FILENAME).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    span_ids = [row["execution_id"] for row in span_lines]
    assert span_ids.count(CHILD_A) == 1
    assert span_ids.count(CHILD_B) == 1
    assert PARENT_ID not in span_ids
    assert SIBLING_OTHER not in span_ids

    # Harvest wrote per-child usage JSON and manifest attribution.
    manifest = json.loads((log_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["linked_child_session_ids"] == [CHILD_A, CHILD_B]
    assert manifest["cost_usd"]["this_project_trajectories"] == pytest.approx(0.0)
    assert manifest["cost_usd"]["this_project_child_sessions"] == pytest.approx(1.0)
    assert manifest["cost_usd"]["session_and_this_project"] == pytest.approx(6.0)
    assert (log_dir / f"child_sessions/{CHILD_A}.usage.json").is_file()
    assert (log_dir / f"child_sessions/{CHILD_B}.usage.json").is_file()


def test_child_session_usage_polling_is_throttled_on_large_fanout(tmp_path: Path) -> None:
    now = [0.0]
    child_ids = [f"00000000-0000-4000-8000-{i:012d}" for i in range(1, 11)]
    client = FakeKosmosClient(
        usages={
            PARENT_ID: _session_usage(PARENT_ID, 1.0),
            **{cid: _session_usage(cid, 0.10) for cid in child_ids},
        },
        conversation=_conv_with_child_handles(child_ids),
    )
    aut = KosmosAgentUnderTest(
        client=client,
        persona_id=PERSONA_ID,
        project_id=PROJECT_ID,
        complete_log_dir=tmp_path / "fanout",
        child_usage_poll_interval_s=60.0,
        child_usage_max_per_poll=3,
        monotonic=lambda: now[0],
    )
    aut.last_session_id = PARENT_ID
    aut.usage_query = aut.usage_query.model_copy(update={"execution_id": PARENT_ID})
    aut._discover_transcript_child_sessions(client._conversation)

    # First poll: queries parent + at most 3 child sessions.
    aut._refresh_usage([])
    child_calls_1 = [eid for eid, _ in client.usage_calls if eid != PARENT_ID]
    assert len(child_calls_1) == 3
    assert child_calls_1 == child_ids[:3]

    # Second poll 5s later: queries next 3 never-polled IDs, does not re-poll first 3.
    now[0] = 5.0
    aut._refresh_usage([])
    child_calls_2 = [eid for eid, _ in client.usage_calls if eid != PARENT_ID]
    assert child_calls_2 == child_ids[:6]


def test_idle_proxy_guard_blocks_idle_when_child_sessions_active_or_unknown() -> None:
    assert child_session_activity_state({}) == ("none", None)
    assert child_session_activity_state({CHILD_A: ""}) == (
        "unknown",
        "child_session_status_unknown",
    )
    assert child_session_activity_state({CHILD_A: "running", CHILD_B: ""}) == (
        "active",
        "child_session_active",
    )
    assert child_session_activity_state({CHILD_A: "success", CHILD_B: "cancelled"}) == (
        "terminal",
        None,
    )

    client = FakeKosmosClient(
        tasks=[],
        conversation=_conv_with_child_handles([CHILD_A]),
    )
    aut = KosmosAgentUnderTest(client=client, persona_id=PERSONA_ID, project_id=PROJECT_ID)
    aut.last_session_id = PARENT_ID
    assert aut.child_sessions_idle_proxy_state() == ("none", None)
    aut._discover_transcript_child_sessions(client._conversation)
    assert aut.child_sessions_idle_proxy_state() == ("unknown", "child_session_status_unknown")


def test_passive_monitor_and_harvest_roll_child_session_usage(tmp_path: Path) -> None:
    client = FakeKosmosClient(
        tasks=[],
        usages={
            PARENT_ID: _session_usage(PARENT_ID, 1.50),
            CHILD_A: _session_usage(CHILD_A, 0.25),
        },
        conversation=_conv_with_child_handles([CHILD_A]),
    )
    mon = KosmosMonitor(
        client,
        session_id=PARENT_ID,
        project_id=PROJECT_ID,
        dest=tmp_path / "mon",
    )
    snap = mon.poll()
    assert snap["linked_child_session_ids"] == [CHILD_A]
    assert snap["spend"]["posted_child_sessions_usd"] == pytest.approx(0.25)
    assert snap["spend"]["posted_total_usd"] == pytest.approx(1.75)

    manifest = harvest_kosmos_session(
        client,
        tmp_path / "harvest",
        session_id=PARENT_ID,
        project_id=PROJECT_ID,
    )
    assert manifest["linked_child_session_ids"] == [CHILD_A]
    assert manifest["cost_usd"]["this_project_child_sessions"] == pytest.approx(0.25)
    assert manifest["cost_usd"]["session_and_this_project"] == pytest.approx(1.75)
    assert manifest["capture_schema"] == CAPTURE_SCHEMA
    assert manifest["kestrel_version"]
    assert audit_child_session_ledger(tmp_path / "harvest")["status"] == "complete"


def _saved_capture(log_dir: Path, manifest: dict[str, Any], child_ids: list[str]) -> Path:
    log_dir.mkdir(parents=True)
    (log_dir / "manifest.json").write_text(json.dumps(manifest))
    (log_dir / "conversation.json").write_text(json.dumps(_conv_with_child_handles(child_ids)))
    return log_dir


@pytest.mark.parametrize(
    ("ledger", "excluded", "status", "missing"),
    [
        (None, [], "ledger_not_captured", [CHILD_A, CHILD_B]),
        ([CHILD_A], [], "incomplete", [CHILD_B]),
        ([CHILD_A], [CHILD_B], "complete", []),
        ([CHILD_A, CHILD_B], [], "complete", []),
    ],
)
def test_audit_child_session_ledger_flags_uncaptured_and_missing_handles(
    tmp_path: Path, ledger: list[str] | None, excluded: list[str], status: str, missing: list[str]
) -> None:
    manifest: dict[str, Any] = {"session_id": PARENT_ID, "project_id": PROJECT_ID,
                                "child_execution_ids": [], "excluded_child_session_ids": excluded}
    if ledger is not None:
        manifest["linked_child_session_ids"] = ledger
    log = _saved_capture(tmp_path / "log", manifest, [CHILD_A, CHILD_B])
    row = audit_child_session_ledger(log)
    assert row["status"] == status
    assert row["missing_child_session_ids"] == missing
    assert row["n_conversation_handles"] == 2
    assert row["n_ledger"] == (None if ledger is None else len(ledger))


def test_audit_children_cli_exits_nonzero_for_any_gap(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from kestrel.evaluation_cli import app

    base = {"session_id": PARENT_ID, "project_id": PROJECT_ID}
    good_manifest = {**base, "linked_child_session_ids": [CHILD_A]}
    good = _saved_capture(tmp_path / "good", good_manifest, [CHILD_A])
    old = _saved_capture(tmp_path / "old", base, [CHILD_A])
    runner = CliRunner()
    ok = runner.invoke(app, ["kosmos", "audit-children", str(good)])
    assert ok.exit_code == 0, ok.output
    absent = tmp_path / "absent"
    bad = runner.invoke(app, ["kosmos", "audit-children", str(good), str(old), str(absent)])
    assert bad.exit_code == 1
    rows = [json.loads(line) for line in bad.output.splitlines()]
    assert [r["status"] for r in rows] == ["complete", "ledger_not_captured", "error"]
