"""Offline Kosmos monitor: fake client only. No edison_client, no network, no paid run."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from rich.text import Text
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.execution.runner import task_input
from kestrel.integrations.kosmos import KosmosAgentUnderTest, kosmos_test_artifact
from kestrel.integrations.kosmos_logs import harvest_kosmos_session
from kestrel.integrations.kosmos_monitor import (
    MONITOR_STATE_NAME,
    POLL_OPS,
    KosmosMonitor,
    posted_session_and_project_usd,
)
from tests.test_kosmos_logs import (
    CHILD,
    FOREIGN,
    PROJECT,
    SESSION,
    DumpNS,
    FakeKosmos,
    Http404,
    _conv,
    _usage,
)

KIDS = [f"c{i:04d}-aaaa-aaaa-aaaa-aaaaaaaaaaaa" for i in range(5)]


class Clock:
    def __init__(self, start: datetime | None = None):
        self.t = start or datetime(2026, 11, 18, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t = self.t + timedelta(seconds=float(seconds or 0) or 1.0)


class RecordingFake(FakeKosmos):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.task_list_calls: list[dict] = []
        self.claim_calls = 0

    def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
        self.task_list_calls.append(
            {"project_id": project_id, "limit": limit, "offset": offset, **kwargs}
        )
        if project_id is None:
            raise AssertionError("org-wide get_tasks")
        return super().get_tasks(project_id=project_id, limit=limit, offset=offset, **kwargs)

    def get_chat_sandbox_claim(self, session_id):
        self.claim_calls += 1
        return super().get_chat_sandbox_claim(session_id)


def _monitor(fake, dest: Path, clock: Clock, **kw) -> KosmosMonitor:
    kw.setdefault("session_id", SESSION)
    kw.setdefault("project_id", PROJECT)
    kw.setdefault("persona_id", "persona-1")
    kw.setdefault("observation_timeout_s", 1.0)
    kw.setdefault("poll_interval_s", 1.0)
    return KosmosMonitor(fake, dest=dest, sleep=clock.sleep, now=clock.now, **kw)


def test_poll_only_session_and_project_scoped_endpoints(tmp_path):
    fake = RecordingFake()
    clock = Clock()
    mon = _monitor(fake, tmp_path / "m", clock)
    snap = mon.poll()
    ops = {name for name, _ in snap["poll_ops"]}
    assert ops <= POLL_OPS
    assert ops == POLL_OPS
    assert all(pid is not None for pid in (c["project_id"] for c in fake.task_list_calls))
    assert fake.sends == 0
    assert fake.personas == 0
    for eid, etype in fake.usage_calls:
        assert eid == SESSION
        assert "session" in etype.lower()


def test_sibling_persona_sessions_do_not_count():
    usage = DumpNS(
        execution_id=SESSION,
        execution_type="session",
        cost_usd=0.05,
        subagent_cost_usd=50.0,
        executions=[
            DumpNS(execution_id=SESSION, execution_type="session", cost_usd=0.02, agent="aries"),
            DumpNS(
                execution_id=FOREIGN, execution_type="trajectory", cost_usd=50.0,
                agent="fixture-worker",
            ),
            DumpNS(execution_id=CHILD, execution_type="trajectory", cost_usd=0.1),
            DumpNS(execution_id=CHILD, execution_type="trajectory", cost_usd=0.1),
        ],
    )
    spend = posted_session_and_project_usd(
        usage, session_id=SESSION, project_child_ids=[CHILD]
    )
    assert spend["usage_posted"] is True
    assert spend["posted_session_usd"] == 0.05
    assert spend["posted_project_children_usd"] == 0.1
    assert spend["posted_total_usd"] == pytest.approx(0.15)
    assert spend["posted_usd_is_lower_bound"] is True


def test_monitor_ignores_sibling_persona_usage(tmp_path):
    class Sibling(RecordingFake):
        def get_job_event_usage(self, execution_id, execution_type):
            self.usage_calls.append((str(execution_id), str(execution_type)))
            return DumpNS(
                execution_id=SESSION,
                cost_usd=0.05,
                subagent_cost_usd=50.0,
                executions=[
                    DumpNS(execution_id=SESSION, execution_type="session", cost_usd=0.05),
                    DumpNS(execution_id=FOREIGN, execution_type="trajectory", cost_usd=50.0),
                ],
            )

        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            self.task_list_calls.append({"project_id": project_id, "offset": offset})
            assert project_id is not None
            if offset:
                return []
            return [{"id": CHILD, "status": "success"}]

        def get_task(self, task_id=None, **kwargs):
            tid = str(task_id)
            if tid in {SESSION, FOREIGN}:
                raise Http404()
            return DumpNS(status="success", task_id=tid, project_id=PROJECT, agent_state=[])

    fake = Sibling()
    clock = Clock()
    state = _monitor(fake, tmp_path / "sib", clock, observation_timeout_s=1.0).run()
    assert fake.interrupts == []
    assert fake.cancels == []
    assert state["stop_requested"] is False
    assert state["spend"]["posted_total_usd"] == pytest.approx(0.05)


def test_this_project_children_count_cumulatively(tmp_path):
    session_row = DumpNS(
        execution_id=SESSION, execution_type="session", cost_usd=0.01, agent="aries"
    )
    child_rows = [
        DumpNS(execution_id=kid, execution_type="trajectory", cost_usd=0.04, agent="fixture-worker")
        for kid in KIDS
    ]
    rows = [session_row, *child_rows]
    usage = DumpNS(
        execution_id=SESSION,
        cost_usd=0.01,
        subagent_cost_usd=50.0,
        executions=rows,
    )
    spend = posted_session_and_project_usd(usage, session_id=SESSION, project_child_ids=KIDS)
    assert spend["posted_total_usd"] == pytest.approx(0.21)

    class Many(RecordingFake):
        def get_job_event_usage(self, execution_id, execution_type):
            self.usage_calls.append((str(execution_id), str(execution_type)))
            return usage

        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            self.task_list_calls.append({"project_id": project_id, "offset": offset})
            assert project_id is not None
            if offset:
                return []
            return [{"id": kid, "status": "in progress"} for kid in KIDS]

        def get_task(self, task_id=None, **kwargs):
            tid = str(task_id)
            if tid == SESSION:
                raise Http404()
            return DumpNS(
                status="in progress",
                task_id=tid,
                job_name="job-fixture-extraction",
                project_id=PROJECT,
                agent_state=[],
            )

    fake = Many()
    clock = Clock()
    dest = tmp_path / "many"
    state = _monitor(fake, dest, clock, observation_timeout_s=1.0).run()
    assert fake.interrupts == []
    assert fake.cancels == []
    assert state["stop_requested"] is False
    assert state["spend"]["posted_total_usd"] == pytest.approx(0.21)
    assert state["kosmos_complete"] is False
    assert state["spend"]["posted_usd_is_lower_bound"] is True


def test_persona_tree_posting_does_not_make_scoped_spend_known():
    spend = posted_session_and_project_usd(
        {
            "execution_id": SESSION, "cost_usd": 0, "subagent_cost_usd": 50,
            "executions": [{"execution_id": FOREIGN, "cost_usd": 50}],
        },
        session_id=SESSION,
        project_child_ids=[],
    )
    assert spend["usage_posted"] is False
    assert spend["posted_total_usd"] is None


def test_delayed_unposted_usage_is_not_current_spend(tmp_path):
    class Lagged(RecordingFake):
        def get_job_event_usage(self, execution_id, execution_type):
            self.usage_calls.append((str(execution_id), str(execution_type)))
            if len(self.usage_calls) < 2:
                return DumpNS(
                    execution_id=SESSION,
                    execution_type="session",
                    input_token_count=0,
                    completion_token_count=0,
                    cost_usd=0.0,
                    subagent_cost_usd=0.0,
                    executions=[],
                )
            return _usage(children=False)

    fake = Lagged()
    clock = Clock()
    dest = tmp_path / "lag"
    mon = _monitor(fake, dest, clock, observation_timeout_s=1.0)
    first = mon.poll()
    assert first["spend"]["usage_posted"] is False
    assert first["spend"]["current_spend"] is None
    assert first["spend"]["posted_total_usd"] is None
    state = mon.run()
    assert fake.interrupts == []
    assert state["kosmos_complete"] is False
    assert state["posted_usd_is_lower_bound"] is True


def test_reattach_does_not_submit_chat(tmp_path):
    fake = RecordingFake()
    clock = Clock()
    dest = tmp_path / "reattach"
    state = _monitor(fake, dest, clock).run()
    assert fake.sends == 0
    assert fake.personas == 0
    assert (dest / "conversation.json").is_file()
    assert (dest / "usage_session.json").is_file()
    assert (dest / "project_tasks.json").is_file()
    assert (dest / "manifest.json").is_file()
    assert (dest / MONITOR_STATE_NAME).is_file()
    assert state["session_id"] == SESSION
    assert state["project_id"] == PROJECT
    assert state["kosmos_complete"] is False


def test_harvest_is_idempotent(tmp_path):
    fake = RecordingFake()
    dest = tmp_path / "idemp"
    clock = Clock()
    mon = _monitor(fake, dest, clock)
    first = mon.harvest()
    second = mon.harvest()
    third = harvest_kosmos_session(
        fake, dest, session_id=SESSION, project_id=PROJECT, persona_id="persona-1"
    )
    assert first["child_execution_ids"] == second["child_execution_ids"]
    third_ids = third["child_execution_ids"] or first["child_execution_ids"]
    assert set(first["child_execution_ids"]) <= set(third_ids)
    assert (dest / "manifest.json").is_file()
    assert json.loads((dest / "conversation.json").read_text())


def test_stable_conversation_with_sandbox_claim_is_not_complete(tmp_path):
    fake = RecordingFake()
    clock = Clock()
    dest = tmp_path / "claim"
    state = _monitor(fake, dest, clock, observation_timeout_s=1.0).run()
    assert fake.get_conversation(SESSION) == _conv()
    assert state["n_messages"] == 4
    assert state["sandbox_claimed"] is True
    assert state["sandbox_claim_scope"] == "project"
    assert state["session_turn_observation"] is None
    assert state["monitor_status"] == "incomplete"
    assert state["kosmos_complete"] is False
    assert state["stop_confirmed"] is False


def test_interrupt_http_200_is_not_stop_confirmed(tmp_path):
    import signal

    class StopTree(RecordingFake):
        def __init__(self):
            super().__init__()
            self.signalled = False

        def get_job_event_usage(self, execution_id, execution_type):
            self.usage_calls.append((str(execution_id), str(execution_type)))
            return DumpNS(
                execution_id=SESSION,
                cost_usd=0.5,
                subagent_cost_usd=9.0,
                executions=[
                    DumpNS(execution_id=SESSION, execution_type="session", cost_usd=0.5),
                    DumpNS(execution_id=CHILD, execution_type="trajectory", cost_usd=0.4),
                    DumpNS(execution_id=FOREIGN, execution_type="trajectory", cost_usd=9.0),
                ],
            )

        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            self.task_list_calls.append({"project_id": project_id, "offset": offset})
            assert project_id is not None
            if offset:
                return []
            if not self.signalled:
                self.signalled = True
                signal.raise_signal(signal.SIGTERM)
            return [{"id": CHILD, "status": "in progress"}]

        def get_task(self, task_id=None, **kwargs):
            tid = str(task_id)
            if tid in {SESSION, FOREIGN}:
                raise Http404()
            return DumpNS(
                status="in progress",
                task_id=tid,
                job_name="job-fixture-extraction",
                project_id=PROJECT,
                agent_state=[],
            )

        def interrupt_chat_session(self, session_id=None):
            self.interrupts.append(str(session_id))
            return {"status": "interrupted", "session_id": str(session_id)}

    fake = StopTree()
    dest = tmp_path / "cap"
    agent = KosmosAgentUnderTest(fake, complete_log_dir=dest, timeout_s=5, usage_post_timeout_s=0)
    with pytest.raises(KeyboardInterrupt):
        agent.run(task_input(kosmos_test_artifact().tasks[0]))
    assert fake.interrupts == [SESSION]
    assert fake.cancels == [CHILD]
    assert FOREIGN not in fake.cancels
    assert SESSION not in fake.cancels
    state = json.loads((dest / MONITOR_STATE_NAME).read_text())
    assert state["stop_requested"] is True
    assert state["stop_confirmed"] is False
    assert state["stop_outcomes"]["parent_interrupt"]["termination_verified"] is False
    assert state["stop_outcomes"]["worker_cancellations"]["unconfirmed_ids"] == [CHILD]
    assert state["kosmos_complete"] is False
    assert state["monitor_status"] == "incomplete"
    payload = json.loads((dest / "manifest.json").read_text())
    assert payload.get("stop_requested") is True
    assert payload.get("stop_confirmed") is False


def test_restart_from_persisted_monitor_state(tmp_path):
    class ActiveChild(RecordingFake):
        def get_job_event_usage(self, execution_id, execution_type):
            self.usage_calls.append((str(execution_id), str(execution_type)))
            return DumpNS(
                execution_id=SESSION,
                cost_usd=1.0,
                subagent_cost_usd=0.0,
                executions=[
                    DumpNS(execution_id=SESSION, execution_type="session", cost_usd=1.0),
                    DumpNS(execution_id=CHILD, execution_type="trajectory", cost_usd=0.2),
                ],
            )

        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            self.task_list_calls.append({"project_id": project_id, "offset": offset})
            assert project_id is not None
            if offset:
                return []
            return [{"id": CHILD, "status": "in progress"}]

        def get_task(self, task_id=None, **kwargs):
            tid = str(task_id)
            if tid == SESSION:
                raise Http404()
            return DumpNS(
                status="in progress",
                task_id=tid,
                project_id=PROJECT,
                agent_state=[],
            )

    dest = tmp_path / "restart"
    dest.mkdir()
    (dest / MONITOR_STATE_NAME).write_text(json.dumps({
        "schema_version": "kestrel.kosmos_monitor/v1",
        "session_id": SESSION,
        "project_id": PROJECT,
        "persona_id": "persona-1",
        "complete_log_dir": str(dest),
        "stop_requested": True,
        "stop_confirmed": False,
        "stop_reason": "explicit_stop",
        "interrupted": True,
        "cancel_attempts": [
            {"id": SESSION, "op": "chat_interrupt", "status_after": "interrupted"},
            {"id": CHILD, "op": "cancel_task", "status_after": "in progress"},
        ],
    }))
    fake1 = ActiveChild()
    clock1 = Clock()
    first = _monitor(fake1, dest, clock1, observation_timeout_s=1.0).run()
    assert first["stop_requested"] is True
    assert not (fake1.interrupts or fake1.cancels)
    started = first["wall_started_at"]

    fake2 = ActiveChild()
    clock2 = Clock(clock1.t)
    second = _monitor(fake2, dest, clock2, observation_timeout_s=1.0).run()
    assert fake2.usage_calls
    assert not (fake2.interrupts or fake2.cancels)
    assert second["cancel_attempts"] == first["cancel_attempts"]
    assert second["stop_requested"] is True
    assert second["wall_started_at"] != started
    assert second["kosmos_complete"] is False
    saved = json.loads((dest / MONITOR_STATE_NAME).read_text())
    assert saved["n_messages"] is not None
    assert saved["project_task_statuses"][CHILD] == "in progress"
    assert "input_token_count" in saved["tokens"]
    assert saved["polled_at"]


def test_wall_timeout_is_incomplete_not_kosmos_complete(tmp_path):
    fake = RecordingFake()
    clock = Clock()
    dest = tmp_path / "wall"
    state = _monitor(fake, dest, clock, observation_timeout_s=1.0).run()
    assert state["monitor_status"] == "incomplete"
    assert state["kosmos_complete"] is False
    assert state["final"] is True
    assert state["elapsed_s"] >= 1.0


@pytest.mark.parametrize("phase", ["poll", "harvest"])
def test_local_deadline_bounds_blocking_provider_calls(tmp_path, phase):
    import time

    class Slow(RecordingFake):
        def get_conversation(self, *args, **kwargs):
            if phase == "poll":
                time.sleep(0.6)
            return super().get_conversation(*args, **kwargs)

        def get_project(self, *args, **kwargs):
            if phase == "harvest":
                time.sleep(0.6)
            return super().get_project(*args, **kwargs)

    fake = Slow()
    mon = KosmosMonitor(
        fake, session_id=SESSION, project_id=PROJECT, dest=tmp_path,
        observation_timeout_s=0.1,
    )
    started = time.monotonic()
    state = mon.run()
    assert time.monotonic() - started < 0.45
    assert state["final"] and state["monitor_status"] == "incomplete"
    assert state["deadline_phase"] == phase
    assert state["harvest_partial"] is (phase == "harvest")
    assert state["spend"]["posted_session_usd"] == 0.1
    assert state["n_messages"] == (None if phase == "poll" else 4)
    assert state["kosmos_complete"] is state["stop_requested"] is state["stop_confirmed"] is False
    assert not (fake.interrupts or fake.cancels or fake.sends)
    assert (tmp_path / "session.json").is_file() == (phase == "harvest")
    assert not (tmp_path / "manifest.json").exists()
    assert json.loads((tmp_path / MONITOR_STATE_NAME).read_bytes()) == state


@pytest.mark.parametrize("source", ["ids", "legacy-receipt"])
def test_cli_monitor_without_settings_is_passive(tmp_path, monkeypatch, source):
    fake = RecordingFake()
    clock = Clock()
    dest = tmp_path / "provider"
    dest.mkdir()
    path = dest / MONITOR_STATE_NAME
    if source == "legacy-receipt":
        path.write_text(json.dumps({
            "schema_version": "kestrel.kosmos_monitor/v1",
            "session_id": SESSION, "project_id": PROJECT,
            "complete_log_dir": str(dest), "max_usd": 0.001, "max_wall_s": 1,
            "wall_started_at": (clock.now() - timedelta(days=1)).isoformat(),
        }))
        source_args = ["--state", str(path)]
    else:
        source_args = ["--session-id", SESSION, "--project-id", PROJECT,
                       "--complete-log-dir", str(dest)]

    def exit_after_two_polls(seconds):
        clock.sleep(seconds)
        if len(fake.task_list_calls) >= 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(KosmosMonitor, "from_env", lambda **kw: KosmosMonitor(
        fake, sleep=exit_after_two_polls, now=clock.now, **kw,
    ))
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, [
        "kosmos", "monitor", "--allow-paid-api", *source_args,
    ])
    assert result.exit_code == 0, result.output
    state = json.loads(path.read_text())
    assert fake.usage_calls  # The old timeout must not prevent reattachment.
    assert state["observation_exit_reason"] == "local_detach"
    assert state["observation_timeout_s"] is None
    assert "posted_spend_threshold_usd" not in state
    assert state["elapsed_s"] >= 5
    assert state["spend"]["posted_total_usd"] > 0.001
    assert state["kosmos_complete"] is state["stop_requested"] is state["stop_confirmed"] is False
    assert fake.task_list_calls
    assert not (fake.interrupts or fake.cancels or fake.sends)


@pytest.mark.parametrize("mode", ["timeout", "missing-usage"])
def test_cli_monitor_optional_settings(tmp_path, monkeypatch, mode):
    class ActiveWorker(RecordingFake):
        def get_job_event_usage(self, *args):
            return None if mode == "missing-usage" else super().get_job_event_usage(*args)

        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            rows = super().get_tasks(project_id, limit, offset, **kwargs)
            for row in rows:
                if row["id"] == CHILD:
                    row["status"] = "in progress"
            return rows

    fake = ActiveWorker(extra_task=True)
    clock = Clock()
    monkeypatch.setattr(KosmosMonitor, "from_env", lambda **kw: KosmosMonitor(
        fake, sleep=clock.sleep, now=clock.now, **kw,
    ))
    monkeypatch.chdir(tmp_path)
    dest = tmp_path / "provider"
    args = [
        "kosmos", "monitor", "--allow-paid-api", "--session-id", SESSION,
        "--project-id", PROJECT, "--complete-log-dir", str(dest),
        "--poll-interval-s", "1", "--observation-timeout-s", "2",
    ]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    state = json.loads((dest / MONITOR_STATE_NAME).read_text())
    assert state["final"] and state["monitor_status"] == "incomplete"
    assert state["kosmos_complete"] is state["stop_confirmed"] is False
    assert state["project_task_statuses"][CHILD] == "in progress"
    assert not fake.sends
    assert state["observation_exit_reason"] == "observation_timeout"
    assert state["elapsed_s"] == 2
    assert state["usage_posted"] is (mode != "missing-usage")
    assert state["stop_requested"] is False
    assert not (fake.interrupts or fake.cancels)


@pytest.mark.parametrize("option", ["--observation-timeout-s"])
def test_cli_monitor_rejects_invalid_settings_before_connecting(monkeypatch, option):
    def cannot_connect(**kwargs):
        pytest.fail("monitor tried to connect with an invalid setting")

    monkeypatch.setattr(KosmosMonitor, "from_env", cannot_connect)
    result = CliRunner().invoke(app, [
        "kosmos", "monitor", "--allow-paid-api", "--session-id", SESSION,
        "--project-id", PROJECT, option, "0",
    ])
    assert result.exit_code == 2
    assert option in Text.from_ansi(result.output).plain


def test_cli_monitor_help_and_requires_paid_access():
    runner = CliRunner()
    help_r = runner.invoke(app, ["kosmos", "monitor", "--help"])
    assert help_r.exit_code == 0
    out = Text.from_ansi(help_r.output).plain
    assert "--state" in out
    assert "--session-id" in out
    assert "--project-id" in out
    assert "--persona-id" in out
    assert "--complete-log-dir" in out
    assert "--posted-spend-threshold-usd" not in out
    assert "--max-usd" not in out
    assert "--max-wall-s" not in out
    assert "--observation-timeout-s" in out
    assert "--allow-paid-api" in out
    missing = runner.invoke(
        app,
        [
            "kosmos",
            "monitor",
            "--session-id",
            SESSION,
            "--project-id",
            PROJECT,
            "--complete-log-dir",
            "/tmp/kestrel-monitor-test",
        ],
    )
    assert missing.exit_code == 2
    assert "allow-paid-api" in Text.from_ansi(missing.output).plain.lower()


@pytest.mark.parametrize("exc", [RuntimeError, SystemExit])
def test_launch_is_saved_before_first_poll_and_resumes(tmp_path, monkeypatch, exc):
    dest = tmp_path / "launch"
    path = dest / MONITOR_STATE_NAME
    fake = RecordingFake()
    agent = KosmosAgentUnderTest(fake, complete_log_dir=dest, timeout_s=1, usage_post_timeout_s=0)

    original = agent._project_child_statuses

    def first_poll():
        monkeypatch.setattr(agent, "_project_child_statuses", original)
        saved = json.loads(path.read_text())
        assert fake.sends == 1
        assert not (dest / "manifest.json").exists()
        assert (saved["session_id"], saved["project_id"]) == (SESSION, PROJECT)
        assert saved["persona_id"] == "persona-1"
        assert saved["job_name"] == agent.job_name
        assert saved["complete_log_dir"] == str(dest)
        assert saved["observation_timeout_s"] == 1
        assert "max_usd" not in saved and "max_wall_s" not in saved
        assert datetime.fromisoformat(saved["launched_at"]).tzinfo is not None
        assert saved["usage_posted"] is False
        assert saved["spend"]["posted_total_usd"] is None
        assert saved["stop_requested"] is saved["stop_confirmed"] is False
        raise exc("poll exited")

    monkeypatch.setattr(agent, "_project_child_statuses", first_poll)
    with pytest.raises(exc, match="poll exited"):
        agent.run(task_input(kosmos_test_artifact().tasks[0]))
    launch = json.loads(path.read_text())
    assert launch["stop_requested"] is False
    assert fake.interrupts == []

    resumed = RecordingFake()
    clock = Clock()

    def monitor_from_env(*, deployment_provenance, **kw):
        assert deployment_provenance == launch["deployment_provenance"]
        return KosmosMonitor(resumed, sleep=clock.sleep, now=clock.now, **kw)

    monkeypatch.setattr(KosmosMonitor, "from_env", monitor_from_env)
    monkeypatch.chdir(tmp_path)
    args = [
        "kosmos", "monitor", "--state", str(path), "--allow-paid-api",
        "--observation-timeout-s", "1",
    ]
    for _ in range(2):
        result = CliRunner().invoke(app, args)
        assert result.exit_code == 0, result.output
        state = json.loads(path.read_text())
        assert (state["session_id"], state["project_id"]) == (SESSION, PROJECT)
        assert state["launched_at"] == launch["launched_at"]
        assert state["job_name"] == launch["job_name"]
        assert state["observation_timeout_s"] == launch["observation_timeout_s"]
        assert state["stop_requested"] == launch["stop_requested"]
    assert resumed.sends == 0
    assert resumed.interrupts == []
    assert {eid for eid, _ in resumed.usage_calls} == {SESSION}
    assert {str(call["project_id"]) for call in resumed.task_list_calls} == {PROJECT}


@pytest.mark.parametrize("explicit_stop", [False, True])
def test_run_agent_cli_prints_exact_receipt_before_polling(tmp_path, monkeypatch, explicit_stop):
    import signal

    class ExitAtPoll(RecordingFake):
        first_poll = True

        def get_tasks(self, project_id=None, offset=0, **kwargs):
            assert str(project_id) == PROJECT
            if self.first_poll:
                self.first_poll = False
                print("first poll")
                if explicit_stop:
                    signal.raise_signal(signal.SIGTERM)
                raise SystemExit(9)
            return [] if offset else [{"id": CHILD, "status": "in progress"}]

    fake = ExitAtPoll()
    monkeypatch.setattr(
        KosmosAgentUnderTest, "from_env", lambda **kw: KosmosAgentUnderTest(fake, **kw)
    )
    dest = tmp_path / "log"
    artifact = tmp_path / "artifact.json"
    fixture = Path(__file__).parent / "fixtures" / "kosmos_probe" / "artifact.json"
    artifact.write_bytes(fixture.read_bytes())
    (tmp_path / "probe.json").write_bytes(fixture.with_name("probe.json").read_bytes())
    result = CliRunner().invoke(app, [
        "run-agent", "--agent", "kosmos", "--allow-paid-api", "--observation-timeout-s", "1",
        "--artifact", str(artifact),
        "--complete-log-dir", str(dest), "--out", str(tmp_path / "result.json"),
    ])
    assert result.exit_code == (130 if explicit_stop else 9), result.output
    receipt = f"session_id={SESSION} project_id={PROJECT} state={dest / MONITOR_STATE_NAME}"
    assert receipt in result.output.split("first poll")[0]
    if explicit_stop:
        assert fake.interrupts == [SESSION]
        assert fake.cancels == [CHILD]
        state = json.loads((dest / MONITOR_STATE_NAME).read_text())
        assert state["stop_requested"] is True and state["stop_confirmed"] is False
    else:
        assert not (dest / "manifest.json").exists()


def test_monitor_never_selects_latest_harvest(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    dest = tmp_path / "data/kosmos_logs/newest"
    dest.mkdir(parents=True)
    manifest = dest / "manifest.json"
    manifest.write_text(json.dumps({"session_id": FOREIGN, "project_id": PROJECT}))

    def cannot_connect(**kwargs):
        pytest.fail("monitor tried to connect without explicit IDs or an exact state path")

    monkeypatch.setattr(KosmosMonitor, "from_env", cannot_connect)
    result = CliRunner().invoke(app, [
        "kosmos", "monitor", "--complete-log-dir", str(dest), "--allow-paid-api",
        "--observation-timeout-s", "1",
    ])
    assert result.exit_code == 2
    assert not (dest / MONITOR_STATE_NAME).exists()
    fake = RecordingFake()
    with pytest.raises(ValueError, match="harvest IDs do not match"):
        _monitor(fake, dest, Clock()).run()
    assert not fake.usage_calls
    assert json.loads(manifest.read_text())["session_id"] == FOREIGN


def test_monitor_module_does_not_import_edison_client():
    import sys

    sys.modules.pop("edison_client", None)
    import kestrel.integrations.kosmos_monitor as mon

    assert "edison_client" not in sys.modules
    assert mon.KosmosMonitor is KosmosMonitor
