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


def test_task_usage_does_not_attribute_rejected_chat_handles():
    unresolved, upstream = KIDS[0], FOREIGN
    spend = posted_session_and_project_usd(
        {
            "execution_id": SESSION, "cost_usd": 1.0,
            "executions": [{"execution_id": cid, "cost_usd": 50.0}
                           for cid in (unresolved, upstream)],
        },
        session_id=SESSION,
        project_child_ids=[unresolved, upstream],
        child_session_scope_rejections={
            unresolved: "get_session_error", upstream: "excluded_project_id",
        },
    )
    assert spend["posted_total_usd"] == 1.0
    assert spend["attributed_child_ids"] == spend["unposted_child_ids"] == []
    assert spend["unresolved_child_session_lookups"] == {unresolved: "get_session_error"}
    assert not spend["child_sessions_usage_complete"]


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
    import signal
    import time

    returned = []

    def block():
        # Expire the armed budget here, so a slow machine cannot spend it in an earlier phase.
        assert 0 < signal.getitimer(signal.ITIMER_REAL)[0] <= 10
        signal.setitimer(signal.ITIMER_REAL, 0.05)
        time.sleep(5)
        returned.append(phase)

    class Slow(RecordingFake):
        def get_conversation(self, *args, **kwargs):
            if phase == "poll":
                block()
            return super().get_conversation(*args, **kwargs)

        def get_project(self, *args, **kwargs):
            if phase == "harvest":
                block()
            return super().get_project(*args, **kwargs)

    fake = Slow()
    mon = KosmosMonitor(
        fake, session_id=SESSION, project_id=PROJECT, dest=tmp_path,
        observation_timeout_s=10,
    )
    state = mon.run()
    assert returned == []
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


class _FakeSignedUrlResponse:
    def __init__(self, body: bytes, status: int = 200):
        self._body = body
        self._offset = 0
        self.status = status

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            chunk = self._body[self._offset :]
            self._offset = len(self._body)
            return chunk
        chunk = self._body[self._offset : self._offset + size]
        self._offset += len(chunk)
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _StorageFake(RecordingFake):
    def __init__(
        self,
        *,
        entries: dict[str, dict],
        tasks: list[dict] | None = None,
        sessions: list[dict] | None = None,
    ):
        super().__init__()
        self._entries = dict(entries)
        self._tasks = list(tasks or [])
        self._sessions = list(sessions or [])

    def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
        self.task_list_calls.append({"project_id": project_id, "offset": offset})
        assert project_id is not None
        return [] if offset else list(self._tasks)

    def get_task(self, task_id=None, **kwargs):
        tid = str(task_id)
        for row in self._tasks:
            if row.get("id") == tid:
                return DumpNS(
                    status=row.get("status", "success"),
                    task_id=tid,
                    project_id=PROJECT,
                    agent_state=[],
                )
        raise Http404()

    def list_sessions(self, project_id=None, limit=50, offset=0, **kwargs):
        return [] if offset else list(self._sessions)

    def search_data_storage(self, project_id=None, limit=100, offset=0, **kwargs):
        if offset:
            return []
        return [
            {"id": eid, "name": entry.get("name"), "project_id": PROJECT}
            for eid, entry in self._entries.items()
        ]

    def get_data_storage_entry(self, entry_id):
        eid = str(entry_id)
        if eid not in self._entries:
            raise Http404()
        raw = dict(self._entries[eid])
        signed_url = raw.pop("signed_url", None)
        payload: dict = {"id": eid, "data_storage": raw}
        if signed_url:
            payload["storage_locations"] = [
                {"storage_config": {"signed_url": signed_url}}
            ]
        return payload


def _sha256_hex(body: bytes) -> str:
    import hashlib

    return hashlib.sha256(body).hexdigest()


def _write_stage_monitor_state(dest: Path, stage_binding: dict) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    (dest / MONITOR_STATE_NAME).write_text(
        json.dumps(
            {
                "schema_version": "kestrel.kosmos_monitor/v1",
                "session_id": SESSION,
                "project_id": PROJECT,
                "persona_id": "persona-1",
                "complete_log_dir": str(dest),
                "stage_binding": stage_binding,
            }
        ),
        encoding="utf-8",
    )


def test_monitor_exits_early_on_verified_stage_handoff_with_signed_url(tmp_path):
    upstream_companion = b'{"stage": "stage_a", "rows": 1}\n'
    upstream_handoff = json.dumps(
        {
            "stage_id": "stage_a",
            "session_id": "prev-session",
            "pending": [],
            "completed": ["stage_a"],
            "outputs": [{"name": "results.json", "sha256": _sha256_hex(upstream_companion)}],
        }
    ).encode()

    current_companion = b'{"stage": "stage_b", "rows": 42}\n'
    current_handoff = json.dumps(
        {
            "stage_id": "stage_b",
            "session_id": SESSION,
            "pending": [],
            "completed": ["stage_b"],
            "outputs": [{"name": "results.json", "sha256": _sha256_hex(current_companion)}],
        }
    ).encode()

    signed_url = "https://storage.googleapis.com/example-bucket/results-stage-b.json?sig=1"
    # Sort upstream UUIDs ahead of current stage UUIDs to ensure matching scans all copies.
    entries = {
        "00000001-0000-0000-0000-000000000001": {
            "name": "stage_handoff.json",
            "content": upstream_handoff.decode(),
        },
        "00000002-0000-0000-0000-000000000002": {
            "name": "results.json",
            "content": upstream_companion.decode(),
        },
        "00000003-0000-0000-0000-000000000003": {
            "name": "stage_handoff.json",
            "content": current_handoff.decode(),
        },
        "00000004-0000-0000-0000-000000000004": {
            "name": "results.json",
            "content": None,
            "signed_url": signed_url,
        },
    }
    child_session_id = "c1111111-1111-1111-1111-111111111111"
    fake = _StorageFake(
        entries=entries,
        tasks=[{"id": CHILD, "status": "success"}],
        sessions=[{"id": child_session_id, "project_id": PROJECT, "status": "success"}],
    )
    dest = tmp_path / "stage_b_log"
    _write_stage_monitor_state(
        dest,
        {
            "pipeline_id": "fixture-pipeline",
            "stage_id": "stage_b",
            "handoff_source_name": "stage_handoff.json",
            "input_checksums": {
                "stage_handoff.json": f"sha256:{_sha256_hex(upstream_handoff)}",
                "results.json": f"sha256:{_sha256_hex(upstream_companion)}",
            },
        },
    )
    downloaded_urls: list[str] = []

    def fake_opener(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        downloaded_urls.append(url)
        assert url == signed_url
        return _FakeSignedUrlResponse(current_companion)

    clock = Clock()
    mon = _monitor(
        fake,
        dest,
        clock,
        observation_timeout_s=3600.0,
        poll_interval_s=10.0,
        signed_url_opener=fake_opener,
    )
    state = mon.run()
    assert state["monitor_status"] == "handoff_complete"
    assert state["observation_exit_reason"] == "handoff_complete"
    assert state["handoff_complete"] is True
    assert state["kosmos_complete"] is False
    assert state["provider_completion_verified"] is False
    assert state["harvest_partial"] is False
    assert state["final"] is True
    assert state["elapsed_s"] < 10.0
    assert state["verified_handoff"]["stage_id"] == "stage_b"
    assert state["verified_handoff"]["n_pending"] == 0
    assert downloaded_urls == [signed_url]


@pytest.mark.parametrize("same_stage_id", [False, True])
def test_monitor_ignores_attached_upstream_input_handoff_with_same_filename(
    tmp_path, same_stage_id
):
    upstream_companion = b'{"rows": 1}\n'
    upstream_handoff = json.dumps(
        {
            "stage_id": "stage_b" if same_stage_id else "stage_a",
            "session_id": SESSION if same_stage_id else "prev-session",
            "pending": [],
            "completed": ["stage_a"],
            "outputs": [{"name": "results.json", "sha256": _sha256_hex(upstream_companion)}],
        }
    ).encode()
    entries = {
        "00000001-0000-0000-0000-000000000001": {
            "name": "stage_handoff.json",
            "content": upstream_handoff.decode(),
        },
        "00000002-0000-0000-0000-000000000002": {
            "name": "results.json",
            "content": upstream_companion.decode(),
        },
    }
    fake = _StorageFake(entries=entries, tasks=[{"id": CHILD, "status": "success"}])
    dest = tmp_path / f"upstream_only_{same_stage_id}"
    _write_stage_monitor_state(
        dest,
        {
            "pipeline_id": "fixture-pipeline",
            "stage_id": "stage_b",
            "handoff_source_name": "stage_handoff.json",
            "input_checksums": {
                "stage_handoff.json": f"sha256:{_sha256_hex(upstream_handoff)}",
                "results.json": f"sha256:{_sha256_hex(upstream_companion)}",
            },
        },
    )
    clock = Clock()
    state = _monitor(fake, dest, clock, observation_timeout_s=1.0, poll_interval_s=1.0).run()
    assert state["monitor_status"] == "incomplete"
    assert state["observation_exit_reason"] == "observation_timeout"
    assert state["handoff_complete"] is False
    assert state["kosmos_complete"] is False


@pytest.mark.parametrize(
    "case", ["pending_nonempty", "sha_mismatch", "active_task", "active_child_session"]
)
def test_monitor_waits_when_handoff_pending_mismatched_or_children_active(tmp_path, case):
    companion = b'{"stage": "stage_b", "rows": 5}\n'
    declared_sha = "0" * 64 if case == "sha_mismatch" else _sha256_hex(companion)
    handoff = json.dumps(
        {
            "stage_id": "stage_b",
            "session_id": SESSION,
            "pending": ["remaining_work"] if case == "pending_nonempty" else [],
            "completed": [] if case == "pending_nonempty" else ["stage_b"],
            "outputs": [{"name": "results.json", "sha256": declared_sha}],
        }
    ).encode()
    entries = {
        "00000001-0000-0000-0000-000000000001": {
            "name": "stage_handoff.json",
            "content": handoff.decode(),
        },
        "00000002-0000-0000-0000-000000000002": {
            "name": "results.json",
            "content": companion.decode(),
        },
    }
    tasks = [{"id": CHILD, "status": "in progress" if case == "active_task" else "success"}]
    sessions = (
        [{"id": "c2222222-2222-2222-2222-222222222222", "project_id": PROJECT, "status": "running"}]
        if case == "active_child_session"
        else []
    )
    fake = _StorageFake(entries=entries, tasks=tasks, sessions=sessions)
    dest = tmp_path / f"wait_{case}"
    _write_stage_monitor_state(
        dest,
        {
            "pipeline_id": "fixture-pipeline",
            "stage_id": "stage_b",
            "handoff_source_name": "stage_handoff.json",
            "input_checksums": {},
        },
    )
    clock = Clock()
    state = _monitor(fake, dest, clock, observation_timeout_s=1.0, poll_interval_s=1.0).run()
    assert state["monitor_status"] == "incomplete"
    assert state["observation_exit_reason"] == "observation_timeout"
    assert state["handoff_complete"] is False
    assert state["kosmos_complete"] is False


def test_monitor_ignores_upstream_handoff_session_id_in_tool_output(tmp_path):
    upstream_sid = "7e83521f-1c10-46b0-8887-9f1ab6c5cc97"
    handoff_json = json.dumps(
        {
            "stage_id": "stage_c",
            "session_id": upstream_sid,
            "project_id": "75ee3fc9-36d9-42ca-a796-9df7256b61fc",
            "pending": [],
        }
    )

    class _UpstreamReadFake(RecordingFake):
        def get_conversation(self, session_id, limit=50, **kwargs):
            return {
                "session_id": str(session_id),
                "messages": [
                    {
                        "role": "tool",
                        "name": "run_cell",
                        "tool_call_id": "tc_read",
                        "content": f"Read dto_splice_handoff.json:\n{handoff_json}",
                    }
                ],
            }

        def get_job_event_usage(self, eid, etype):
            self.usage_calls.append((str(eid), str(etype)))
            cost = 9.27 if str(eid) == upstream_sid else 5.20
            return DumpNS(
                cost_usd=cost,
                subagent_cost_usd=0.0,
                executions=[
                    DumpNS(
                        execution_id=str(eid),
                        execution_type="session",
                        agent="aries",
                        cost_usd=cost,
                        input_token_count=10,
                        completion_token_count=2,
                        by_model=[],
                    )
                ],
            )

    fake = _UpstreamReadFake()
    clock = Clock()
    snap = _monitor(fake, tmp_path / "upstream_handoff", clock).poll()

    assert snap["linked_child_session_ids"] == []
    assert all(eid != upstream_sid for eid, _ in fake.usage_calls)
    assert snap["spend"]["posted_total_usd"] == pytest.approx(5.20)

def test_monitor_rejects_foreign_and_unverified_child_sessions_from_spend(tmp_path):
    upstream_sess = "1fecfac9-0c24-48d3-92f1-2b79706b36c9"
    upstream_proj = "f4181e67-8783-40d4-831d-7e7144f811a5"
    legit_child = "36e6b57d-bcd6-4f3d-a801-4db23b614c31"
    unverified_child = "99999999-9999-4999-8999-999999999999"

    class ScopedFake(RecordingFake):
        def get_session(self, session_id):
            sid = str(session_id)
            if sid == SESSION:
                return [
                    {
                        "id": sid,
                        "type": "project",
                        "type_id": PROJECT,
                        "created_at": "2026-12-08T21:09:36Z",
                    }
                ]
            if sid == legit_child:
                return [
                    {
                        "id": sid,
                        "type": "project",
                        "type_id": PROJECT,
                        "created_at": "2026-12-08T21:12:00Z",
                    }
                ]
            if sid == upstream_sess:
                return [
                    {
                        "id": sid,
                        "type": "project",
                        "type_id": upstream_proj,
                        "created_at": "2026-12-08T18:00:00Z",
                    }
                ]
            raise RuntimeError("403 forbidden")

        def get_conversation(self, session_id, **kwargs):
            return {
                "session_id": SESSION,
                "messages": [
                    {
                        "role": "tool",
                        "name": "run_cell",
                        "content": (
                            json.dumps({"session_id": upstream_sess, "project_id": upstream_proj})
                            + f"\nReturned handle: chat:{legit_child}\n"
                            + f"Returned handle: chat:{unverified_child}\n"
                        ),
                    }
                ],
            }

        def get_tasks(self, project_id=None, **kwargs):
            return []

        def get_job_event_usage(self, execution_id, execution_type):
            eid = str(execution_id)
            if eid == upstream_sess:
                return {
                    "execution_id": upstream_sess,
                    "execution_type": "session",
                    "cost_usd": 10.126708,
                    "input_token_count": 5000,
                    "completion_token_count": 500,
                    "executions": [],
                }
            if eid == legit_child:
                return {
                    "execution_id": legit_child,
                    "execution_type": "session",
                    "cost_usd": 0.40,
                    "input_token_count": 400,
                    "completion_token_count": 40,
                    "executions": [],
                }
            return {
                "execution_id": SESSION,
                "execution_type": "session",
                "cost_usd": 1.20,
                "input_token_count": 1000,
                "completion_token_count": 100,
                "executions": [],
            }

    dest = tmp_path / "mon"
    dest.mkdir()
    # Seed a polluted prior monitor.json containing the upstream session ID.
    (dest / MONITOR_STATE_NAME).write_text(
        json.dumps(
            {
                "schema_version": "kestrel.kosmos_monitor/v1",
                "session_id": SESSION,
                "project_id": PROJECT,
                "linked_child_session_ids": [upstream_sess],
            }
        ),
        encoding="utf-8",
    )

    mon = _monitor(ScopedFake(), dest, Clock())
    mon._load_state()
    snap = mon.poll()
    assert snap["linked_child_session_ids"] == [legit_child]
    assert snap["excluded_child_session_ids"] == [upstream_sess]
    assert snap["spend"]["unresolved_child_session_lookups"] == {
        unverified_child: "get_session_error",
    }
    assert not snap["spend"]["child_sessions_usage_complete"]
    assert snap["spend"]["posted_child_sessions_usd"] == pytest.approx(0.40)
    assert snap["spend"]["posted_total_usd"] == pytest.approx(1.60)
    assert snap["spend"]["unposted_child_session_ids"] == []


def test_stage_runner_extracts_upstream_handoff_exclusion_ids(tmp_path):
    from kestrel.models.handoff import HandoffManifest, HandoffOutput
    from kestrel.pipelines.stage_runner import _upstream_handoff_exclusion_ids

    upstream_sess = "1fecfac9-0c24-48d3-92f1-2b79706b36c9"
    upstream_proj = "f4181e67-8783-40d4-831d-7e7144f811a5"
    hdir = tmp_path / "upstream_stage"
    hdir.mkdir()
    (hdir / "stage_handoff.json").write_text(
        json.dumps({"session_id": upstream_sess, "project_id": upstream_proj}),
        encoding="utf-8",
    )
    manifest = HandoffManifest(
        producer="kestrel",
        stage_id="upstream_stage",
        run_id="run-1",
        outputs=[HandoffOutput(name="stage_handoff.json", path="stage_handoff.json")],
        n_completed=1,
        n_pending=0,
    )
    (hdir / "handoff.json").write_text(manifest.model_dump_json(indent=2), encoding="utf-8")

    sess_ids, proj_ids = _upstream_handoff_exclusion_ids({"upstream_stage": hdir})
    assert sess_ids == {upstream_sess}
    assert proj_ids == {upstream_proj}

def test_monitor_reattach_preserves_pre_nudge_spend_and_updates_turn_spend(tmp_path):
    dest = tmp_path / "reattach-turn-spend"
    dest.mkdir(parents=True)
    state_path = dest / MONITOR_STATE_NAME
    pre_nudge = {
        "captured_at": "2026-12-08T10:00:00+00:00",
        "usage_posted": True,
        "posted_session_usd": 0.50,
        "posted_project_trajectories_usd": 0.0,
        "posted_sub_project_children_usd": 0.0,
        "posted_child_sessions_usd": 0.0,
        "posted_project_children_usd": 0.0,
        "posted_total_usd": 0.50,
        "tokens": {
            "input_token_count": 1000,
            "completion_token_count": 200,
            "subagent_input_token_count": 0,
            "subagent_completion_token_count": 0,
        },
        "child_usage_status": "known",
        "unposted_child_ids": [],
        "posted_usd_is_lower_bound": True,
    }
    state_path.write_text(
        json.dumps(
            {
                "schema_version": "kestrel.kosmos_monitor/v1",
                "session_id": SESSION,
                "project_id": PROJECT,
                "persona_id": "persona-1",
                "complete_log_dir": str(dest.resolve()),
                "handoff_continuation": {
                    "enabled": True,
                    "completion_gate": "heuristic_idle_proxy",
                    "provider_completion_verified": False,
                    "max_nudges": 2,
                    "settle_seconds": 60.0,
                    "confirmed_dispatches": 1,
                    "unknown_outcomes": 0,
                    "limit_reached": False,
                    "blocked_reason": None,
                    "dispatches": [
                        {
                            "ordinal": 1,
                            "trigger_turn_key": "turn-1",
                            "outcome": "confirmed",
                            "pre_nudge_spend": pre_nudge,
                        }
                    ],
                },
            }
        ),
        encoding="utf-8",
    )

    class _LiveSpendFake(RecordingFake):
        def get_job_event_usage(self, execution_id, execution_type):
            return {
                "execution_id": SESSION,
                "execution_type": "session",
                "cost_usd": 1.35,
                "subagent_cost_usd": 0.0,
                "input_token_count": 2500,
                "completion_token_count": 500,
                "executions": [
                    {
                        "execution_id": SESSION,
                        "execution_type": "session",
                        "agent": "aries",
                        "cost_usd": 1.35,
                    }
                ],
            }

        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            self.task_list_calls.append(
                {"project_id": project_id, "limit": limit, "offset": offset, **kwargs}
            )
            return []

    fake = _LiveSpendFake()
    clock = Clock()
    mon = _monitor(fake, dest, clock, observation_timeout_s=1)
    state = mon.run()
    manifest = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))

    assert state["handoff_continuation"]["dispatches"][0]["pre_nudge_spend"] == pre_nudge
    for doc in (state, manifest):
        ts = doc["turn_spend"]
        assert ts["n_turns"] == 2
        assert ts["n_confirmed_nudges"] == 1
        assert ts["eventual_consistency_approximate"] is True
        t1, t2 = ts["turn_spend_deltas"]
        assert t1["delta_status"] == "known"
        assert t1["posted_total_usd"] == pytest.approx(0.50)
        assert t2["delta_status"] == "known"
        assert t2["posted_total_usd"] == pytest.approx(0.85)


@pytest.mark.parametrize(
    ("prior_n", "live_n", "claimed", "expected_dispatch"),
    [
        (2, 2, False, "cleared_not_dispatched"),
        (2, 2, True, "pending"),
        (2, 3, False, "pending"),
        (None, 2, False, "pending"),
    ],
)
def test_monitor_reattach_clears_pending_dispatch_only_when_n_messages_unchanged(
    tmp_path: Path,
    prior_n: int | None,
    live_n: int,
    claimed: bool,
    expected_dispatch: str,
) -> None:
    dest = tmp_path / f"pending_{prior_n}_{live_n}_{claimed}"
    dest.mkdir()
    seed: dict = {
        "schema_version": "kestrel.kosmos_monitor/v1",
        "session_id": SESSION,
        "project_id": PROJECT,
        "complete_log_dir": str(dest.resolve()),
        "monitor_status": "dispatching",
        "continuation_dispatch": "pending",
        "final": False,
    }
    if prior_n is not None:
        seed["continuation_dispatch_prior_n_messages"] = prior_n
    (dest / MONITOR_STATE_NAME).write_text(json.dumps(seed), encoding="utf-8")

    class _PendingFake(RecordingFake):
        def get_conversation(self, session_id):
            return {
                "id": str(session_id),
                "messages": [{"role": "user", "content": f"m{i}"} for i in range(live_n)],
            }

        def get_chat_sandbox_claim(self, session_id):
            self.claim_calls += 1
            return {"id": "claim-1"} if claimed else None

        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            self.task_list_calls.append(
                {"project_id": project_id, "limit": limit, "offset": offset, **kwargs}
            )
            return [{"id": CHILD, "status": "success"}]

    fake = _PendingFake()
    clock = Clock()
    state = _monitor(fake, dest, clock, observation_timeout_s=1.0, poll_interval_s=1.0).run()
    assert state["final"] is True
    assert state["continuation_dispatch"] == expected_dispatch
    if expected_dispatch == "cleared_not_dispatched":
        assert "continuation_dispatch_prior_n_messages" not in state


def test_monitor_poll_scopes_subagent_tokens_to_this_project_children(tmp_path: Path) -> None:
    """KosmosMonitor.poll() excludes persona-tree sibling tokens from snapshot['tokens']."""
    foreign_id = "ffffffff-ffff-4fff-8fff-ffffffffffff"

    class _SiblingTreeFake(RecordingFake):
        def get_job_event_usage(self, execution_id, execution_type):
            return {
                "execution_id": SESSION,
                "execution_type": "session",
                "cost_usd": 1.0,
                "subagent_cost_usd": 55.0,
                "input_token_count": 500,
                "completion_token_count": 50,
                "subagent_input_token_count": 999999,
                "subagent_completion_token_count": 88888,
                "executions": [
                    {
                        "execution_id": SESSION,
                        "execution_type": "session",
                        "agent": "aries",
                        "cost_usd": 1.0,
                        "input_token_count": 500,
                        "completion_token_count": 50,
                    },
                    {
                        "execution_id": CHILD,
                        "execution_type": "trajectory",
                        "agent": "heron",
                        "cost_usd": 5.0,
                        "input_token_count": 2000,
                        "completion_token_count": 200,
                    },
                    {
                        "execution_id": foreign_id,
                        "execution_type": "trajectory",
                        "agent": "heron",
                        "cost_usd": 50.0,
                        "input_token_count": 997999,
                        "completion_token_count": 88688,
                    },
                ],
            }

        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            return [{"id": CHILD, "status": "success"}]

    fake = _SiblingTreeFake()
    dest = tmp_path / "scoped_monitor_tokens"
    dest.mkdir()
    mon = _monitor(fake, dest, Clock(), observation_timeout_s=10.0, poll_interval_s=1.0)
    snap = mon.poll()
    assert snap["tokens"]["input_token_count"] == 500
    assert snap["tokens"]["completion_token_count"] == 50
    assert snap["tokens"]["subagent_input_token_count"] == 2000
    assert snap["tokens"]["subagent_completion_token_count"] == 200
    assert snap["spend"]["posted_total_usd"] == pytest.approx(6.0)


def test_monitor_auto_freezes_verified_handoff_from_stage_binding(tmp_path):
    from kestrel.api.files import sha256_file
    from kestrel.execution.splice_freeze import HANDOFF_FILENAME
    from kestrel.models.handoff import load_handoff

    comp_a = b'{"stage": "stage_b", "part": "a"}\n'
    comp_b = b'{"stage": "stage_b", "part": "b"}\n'
    handoff_body = json.dumps(
        {
            "stage_id": "stage_b",
            "run_id": "run-auto-freeze",
            "session_id": SESSION,
            "pending": [],
            "completed": ["stage_b"],
            "outputs": [
                {"name": "part_a.json", "sha256": _sha256_hex(comp_a)},
                {"name": "part_b.json", "sha256": _sha256_hex(comp_b)},
            ],
        }
    ).encode()
    signed_url = "https://storage.googleapis.com/example-bucket/part_b.json?sig=2"
    entries = {
        "00000001-0000-0000-0000-000000000001": {
            "name": "stage_handoff.json",
            "content": handoff_body.decode(),
        },
        "00000002-0000-0000-0000-000000000002": {
            "name": "part_a.json",
            "content": comp_a.decode(),
        },
        "00000003-0000-0000-0000-000000000003": {
            "name": "part_b.json",
            "content": None,
            "signed_url": signed_url,
        },
    }
    fake = _StorageFake(entries=entries, tasks=[{"id": CHILD, "status": "success"}])
    dest = tmp_path / "stage_b_log"
    freeze_dir = tmp_path / "handoffs" / "stage_b"
    _write_stage_monitor_state(
        dest,
        {
            "pipeline_id": "fixture-pipeline",
            "stage_id": "stage_b",
            "handoff_source_name": "stage_handoff.json",
            "required_outputs": ["part_a.json", "part_b.json"],
            "freeze_dir": str(freeze_dir),
        },
    )

    def fake_opener(req, timeout=None):
        return _FakeSignedUrlResponse(comp_b)

    clock = Clock()
    mon = _monitor(
        fake,
        dest,
        clock,
        observation_timeout_s=60.0,
        poll_interval_s=5.0,
        signed_url_opener=fake_opener,
    )
    state = mon.run()
    assert state["observation_exit_reason"] == "handoff_complete"
    assert state["frozen_handoff"]["frozen"] is True
    assert state["frozen_handoff"]["freeze_dir"] == str(freeze_dir.resolve())
    handoff_path = freeze_dir / HANDOFF_FILENAME
    assert handoff_path.is_file()
    assert state["frozen_handoff"]["handoff_path"] == str(handoff_path.resolve())
    assert state["frozen_handoff"]["handoff_sha256"] == sha256_file(handoff_path)
    loaded = load_handoff(handoff_path)
    assert loaded.stage_id == "stage_b"
    assert loaded.n_pending == 0
    assert (freeze_dir / "stage_handoff.json").read_bytes() == handoff_body
    assert (freeze_dir / "part_a.json").read_bytes() == comp_a
    assert (freeze_dir / "part_b.json").read_bytes() == comp_b
    for out in loaded.outputs:
        assert sha256_file(freeze_dir / out.name) == out.sha256


def test_cli_monitor_freeze_dir_option_materializes_handoff(monkeypatch, tmp_path):
    from kestrel.execution.splice_freeze import HANDOFF_FILENAME
    from kestrel.models.handoff import load_handoff

    comp = b'{"stage": "stage_c", "ok": true}\n'
    handoff_body = json.dumps(
        {
            "stage_id": "stage_c",
            "run_id": "run-cli-freeze",
            "session_id": SESSION,
            "pending": [],
            "completed": ["stage_c"],
            "outputs": [{"name": "results.json", "sha256": _sha256_hex(comp)}],
        }
    ).encode()
    entries = {
        "00000001-0000-0000-0000-000000000001": {
            "name": "stage_handoff.json",
            "content": handoff_body.decode(),
        },
        "00000002-0000-0000-0000-000000000002": {
            "name": "results.json",
            "content": comp.decode(),
        },
    }
    fake = _StorageFake(entries=entries, tasks=[{"id": CHILD, "status": "success"}])
    dest = tmp_path / "stage_c_log"
    _write_stage_monitor_state(
        dest,
        {
            "pipeline_id": "fixture-pipeline",
            "stage_id": "stage_c",
            "handoff_source_name": "stage_handoff.json",
        },
    )
    freeze_dir = tmp_path / "cli_freeze_target"
    clock = Clock()
    monkeypatch.setattr(
        KosmosMonitor,
        "from_env",
        lambda **kw: KosmosMonitor(fake, sleep=clock.sleep, now=clock.now, **kw),
    )
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(
        app,
        [
            "kosmos",
            "monitor",
            "--allow-paid-api",
            "--state",
            str(dest / MONITOR_STATE_NAME),
            "--freeze-dir",
            str(freeze_dir),
            "--poll-interval-s",
            "1",
            "--observation-timeout-s",
            "30",
        ],
    )
    assert result.exit_code == 0, result.output
    assert (freeze_dir / HANDOFF_FILENAME).is_file()
    assert (freeze_dir / "results.json").read_bytes() == comp
    loaded = load_handoff(freeze_dir / HANDOFF_FILENAME)
    assert loaded.stage_id == "stage_c"
    state = json.loads((dest / MONITOR_STATE_NAME).read_text(encoding="utf-8"))
    assert state["frozen_handoff"]["frozen"] is True
    assert state["frozen_handoff"]["freeze_dir"] == str(freeze_dir.resolve())


def test_freeze_verified_stage_handoff_leaves_dest_untouched_when_incomplete(tmp_path):
    from kestrel.execution.splice_freeze import freeze_verified_stage_handoff

    log_dir = tmp_path / "empty_log"
    log_dir.mkdir()
    freeze_dir = tmp_path / "never_created"
    res = freeze_verified_stage_handoff(
        log_dir,
        freeze_dir,
        stage_binding={"stage_id": "stage_x", "handoff_source_name": "stage_handoff.json"},
        expected_session_id=SESSION,
    )
    assert res["frozen"] is False
    assert res["status"] == "missing"
    assert not freeze_dir.exists()


def test_monitor_records_updated_utc_finished_at_and_total_elapsed_from_launched_at(tmp_path):
    dest = tmp_path / "reattach_wall"
    dest.mkdir()
    clock = Clock()
    launched_at = (clock.now() - timedelta(seconds=120)).isoformat()
    (dest / MONITOR_STATE_NAME).write_text(
        json.dumps(
            {
                "schema_version": "kestrel.kosmos_monitor/v1",
                "session_id": SESSION,
                "project_id": PROJECT,
                "persona_id": "persona-1",
                "complete_log_dir": str(dest),
                "launched_at": launched_at,
            }
        ),
        encoding="utf-8",
    )
    fake = FakeKosmos()
    mon = _monitor(fake, dest, clock, observation_timeout_s=3, poll_interval_s=1)
    state = mon.run()
    assert state["final"] is True
    assert state["observation_exit_reason"] == "observation_timeout"
    assert state["updated_utc"] == state["polled_at"]
    assert state["finished_at"] == state["updated_utc"]
    assert state["monitor_elapsed_s"] == pytest.approx(3.0)
    assert state["elapsed_s"] == pytest.approx(123.0)
    persisted = json.loads((dest / MONITOR_STATE_NAME).read_text(encoding="utf-8"))
    assert persisted["finished_at"] == state["finished_at"]
    assert persisted["updated_utc"] == state["updated_utc"]
    assert persisted["elapsed_s"] == pytest.approx(123.0)
