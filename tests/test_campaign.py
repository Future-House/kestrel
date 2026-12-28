"""Campaigns run against a scripted ACP agent process; no model is called."""

import asyncio
import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from kestrel.campaign import controller
from kestrel.campaign.acp import acp_agent
from kestrel.campaign.controller import run_campaign, run_task
from kestrel.campaign.plan import load_plan
from kestrel.campaign.store import Refused, State, Store
from kestrel.cli import app

AGENT = Path(__file__).parent / "fixtures" / "acp_agent.py"
TASK = "c/main/draft"


class Lab:
    def __init__(self, root: Path):
        self.root = root
        self.log = root / "agent.log"
        self.store = Store(root / "store")

    def create(self, *tasks, features=(), **limits):
        for task in tasks:
            (self.root / task.setdefault("workspace", task["id"])).mkdir(exist_ok=True)
            task.setdefault("agent", "scripted")
        command = [sys.executable, str(AGENT), str(self.log)]
        plan = self.root / "plan.yaml"
        plan.write_text(yaml.safe_dump({
            "schema_version": "kestrel.campaign/v1", "id": "c", "objective": "Test",
            "limits": limits,
            "agents": {"scripted": {"command": [*command, *features]},
                       "other": {"command": command}},
            "investigations": [{"id": "main", "objective": "Test", "tasks": list(tasks)}],
        }))
        self.store.open(create=True).create(load_plan(plan))
        return self

    def run(self, task=TASK, **options):
        return asyncio.run(run_task(self.store, task, acp_agent, **options))

    def task(self, name="draft"):
        tasks = self.store.snapshot("c")["tasks"]
        return next(task for task in tasks if task["id"] == f"c/main/{name}")

    def lines(self, word):
        text = self.log.read_text() if self.log.exists() else ""
        return [line for line in text.splitlines() if line.startswith(word)]

    def events(self, kind):
        return [event for event in self.store.events("c") if event["kind"] == kind]


@pytest.fixture
def lab(tmp_path):
    return Lab(tmp_path)


def draft(prompt, **fields):
    return {"id": "draft", "prompt": prompt, **fields}


def gone(pid):
    for _ in range(100):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_campaign_passes_hashed_outputs_between_agents(lab):
    lab.create(
        draft("say Done\ntool Search\nwrite notes.txt evidence\ncost 0.25",
              outputs=["notes.txt"], reserve_usd=1),
        {"id": "check", "agent": "other", "prompt": "write report.txt ok",
         "depends_on": ["draft"], "outputs": ["report.txt"], "reserve_usd": 1},
        max_usd=3,
    )
    assert asyncio.run(run_campaign(lab.store, "c", acp_agent))
    first, second = lab.task()["attempts"][0], lab.task("check")["attempts"][0]
    delivered = first["handoff"]["outputs"][0]
    assert second["handoff"]["input_checksums"] == {"notes.txt": delivered["sha256"]}
    assert (lab.root / "check/notes.txt").read_text() == "evidence"
    assert lab.store.artifact(first["reply_sha256"]).read_text() == "Done"
    assert first["session_tokens"] == 100
    # The second agent reported no cost, so its whole reservation stays charged.
    view = lab.store.snapshot("c")
    assert (view["charged_usd"], view["attempts_without_cost"]) == (1.25, 1)
    session = lab.events("session")[0]["data"]
    assert (session["agent_name"], session["opened"]) == ("scripted", "new")
    assert lab.events("tool_call")[0]["data"]["title"] == "Search"
    assert lab.lines("start") == ["start 1", "start 1"]
    assert asyncio.run(run_campaign(lab.store, "c", acp_agent))
    assert len(lab.lines("prompt")) == 2


KILL = """
import asyncio, os, signal, sys
from pathlib import Path
from kestrel.campaign.acp import acp_agent
from kestrel.campaign.controller import run_campaign
from kestrel.campaign.store import Store
root, method, when = sys.argv[1:]
original = getattr(Store, method)
def killed(self, *args, **kwargs):
    if when == "after":
        original(self, *args, **kwargs)
    os.kill(os.getpid(), signal.SIGKILL)
setattr(Store, method, killed)
asyncio.run(run_campaign(Store(Path(root)), "c", acp_agent))
"""


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("method", ["start", "launched", "session", "sending", "usage", "finish"])
def test_killed_controller_never_repeats_or_loses_work(lab, method, when):
    lab.create(draft("cost 0.5\nwrite a.txt x", outputs=["a.txt"], reserve_usd=1), max_usd=5)
    killed = subprocess.run(
        [sys.executable, "-c", KILL, str(lab.store.root), method, when], timeout=30
    )
    assert killed.returncode == -signal.SIGKILL
    for _ in range(100):  # The orphaned agent exits when its input closes.
        lab.store.recover()
        if lab.task()["status"] not in ("starting", "running"):
            break
        time.sleep(0.05)
    sent = method in ("usage", "finish") or (method, when) == ("sending", "after")
    if (method, when) == ("finish", "after"):
        assert lab.task()["status"] == "succeeded"
        assert lab.store.snapshot("c")["charged_usd"] == 0.5
    elif sent:
        assert lab.task()["status"] == "unknown"
        assert lab.store.snapshot("c")["charged_usd"] == 1
    else:
        assert lab.task()["status"] == "ready"
        assert lab.store.snapshot("c")["charged_usd"] == 0
        assert lab.lines("prompt") == []
    before = len(lab.lines("prompt"))
    finished = asyncio.run(run_campaign(lab.store, "c", acp_agent))
    assert finished == (not sent or lab.task()["status"] == "succeeded")
    assert len(lab.lines("prompt")) == before + (0 if sent else 1)
    attempts = lab.task()["attempts"]
    assert len({a["id"] for a in attempts}) == len(attempts)
    assert len(lab.events("starting")) == len(lab.events("ended")) == len(attempts)


def test_recovery_leaves_an_attempt_whose_agent_is_alive(lab):
    lab.create(draft("cost 0.1\nblock"))
    subprocess.run([sys.executable, "-c", KILL, str(lab.store.root), "usage", "before"], timeout=30)
    # The agent is blocked and still holds the lock it inherited, although its controller is dead.
    group = lab.task()["attempts"][0]["process_group"]
    held = False
    try:
        with lab.store.lock(TASK):
            pass
    except Refused:
        held = True
        assert lab.store.recover() == []
        assert lab.task()["status"] == "running"
    finally:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(group, signal.SIGKILL)
    assert held
    assert gone(group)
    assert lab.store.recover() == [f"{TASK}#1"]


def test_recovery_waits_for_commands_that_outlive_the_agent(lab):
    lab.create(draft("child\ncost 0.1\nwait"))
    subprocess.run([sys.executable, "-c", KILL, str(lab.store.root), "usage", "before"], timeout=30)
    group = lab.task()["attempts"][0]["process_group"]
    child = int(lab.lines("child")[0].split()[1])
    try:
        with contextlib.suppress(ProcessLookupError):
            os.kill(group, signal.SIGKILL)
        assert gone(group)
        with lab.store.lock(TASK):  # The child does not hold the lock.
            pass
        assert lab.store.recover() == []
        assert lab.task()["status"] == "running"
    finally:
        os.kill(child, signal.SIGKILL)
    assert gone(child)
    assert lab.store.recover() == [f"{TASK}#1"]


def test_agent_crash_is_unknown_until_a_person_resolves_it(lab, monkeypatch):
    lab.create(draft("write a.txt x\ncrash", outputs=["a.txt"]))
    assert lab.run()[1] == State.UNKNOWN
    with pytest.raises(Refused, match="is unknown"):
        lab.run(retry=True)
    arguments = ["campaign", "resolve", f"{TASK}#1", "--outcome", "succeeded", "--by", "Reviewer",
                 "--reason", "a.txt is complete", "--store", str(lab.store.root)]
    monkeypatch.setenv("KESTREL_AGENT_SESSION", "1")
    assert CliRunner().invoke(app, arguments).exit_code == 2
    monkeypatch.delenv("KESTREL_AGENT_SESSION")
    assert CliRunner().invoke(app, arguments).exit_code == 0
    assert lab.task()["status"] == "succeeded"
    assert lab.events("resolved")[0]["data"]["by"] == "Reviewer"
    assert CliRunner().invoke(app, arguments).exit_code == 2


def test_permission_requests_are_denied_and_recorded(lab):
    lab.create(draft("ask Delete everything"))
    assert lab.run()[1] == State.SUCCEEDED
    assert lab.lines("answer") == ["answer no"]
    assert lab.events("permission_denied")[0]["data"]["title"] == "Delete everything"


def test_an_activity_that_cannot_be_recorded_makes_the_outcome_unknown(lab, monkeypatch):
    def full(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(Store, "usage", full)
    lab.create(draft("cost 0.5"))
    _, state, reason = lab.run()
    assert state == State.UNKNOWN and "disk full" in reason


def test_agent_log_is_kept_apart_from_kestrel_messages(lab, capfd):
    lab.create(draft("warn low memory\nerror no"))
    lab.run()
    log = Path(lab.task()["attempts"][0]["log"])
    assert log.read_text() == "low memory\n" and log.stat().st_mode & 0o077 == 0
    assert "low memory" not in capfd.readouterr().err
    status = CliRunner().invoke(app, ["campaign", "status", "c", "--store", str(lab.store.root)])
    assert str(log) in status.output


async def _cancel_when_prompted(lab):
    running = asyncio.create_task(run_task(lab.store, TASK, acp_agent))
    while not lab.lines("prompt"):
        await asyncio.sleep(0.02)
    lab.store.cancel(TASK)
    return await running


def test_cancel_waits_for_the_agent_and_stops_its_children(lab):
    lab.create(draft("child\nwait"))
    assert asyncio.run(_cancel_when_prompted(lab))[1] == State.CANCELLED
    assert gone(int(lab.lines("child")[0].split()[1]))


def test_unconfirmed_cancel_is_unknown_and_stops_the_agent(lab, monkeypatch):
    monkeypatch.setattr(controller, "CANCEL_GRACE_SECONDS", 0.3)
    monkeypatch.setattr("kestrel.campaign.acp.EXIT_SECONDS", 0.3)
    lab.create(draft("ignore"))
    _, state, reason = asyncio.run(_cancel_when_prompted(lab))
    assert state == State.UNKNOWN and "did not confirm" in reason
    assert gone(lab.task()["attempts"][0]["process_group"])


def test_cancel_before_the_prompt_is_sent_withdraws_the_task(lab, monkeypatch):
    lab.create(draft("say hi"))
    launched = Store.launched

    def cancel_first(self, *args):
        launched(self, *args)
        self.cancel(TASK)

    monkeypatch.setattr(Store, "launched", cancel_first)
    assert lab.run()[1] == State.CANCELLED
    assert lab.lines("prompt") == [] and lab.store.ready("c") == []
    monkeypatch.undo()
    assert lab.run(retry=True)[1] == State.SUCCEEDED


@pytest.mark.parametrize("limits, prompt, reason", [
    ({"attempt_seconds": 0.5}, "wait", "0.5 second limit"),
    ({"max_usd": 5}, "cost 2\nwait", r"passed the \$1.00 reservation"),
], ids=["time", "cost"])
def test_an_attempt_that_passes_a_limit_is_stopped(lab, limits, prompt, reason):
    lab.create(draft(prompt, reserve_usd=1), **limits)
    _, state, found = lab.run()
    assert state == State.FAILED
    assert re.search(reason, found)


def test_limits_refuse_new_attempts_before_launch(lab):
    lab.create(draft("error no", reserve_usd=2), {"id": "b", "prompt": "say b", "reserve_usd": 2},
               max_usd=3)
    assert lab.run()[1] == State.FAILED
    with pytest.raises(Refused, match="would exceed"):
        lab.run("c/main/b")
    assert len(lab.lines("start")) == 1


@pytest.mark.parametrize("prompt, charged", [("cost -5", 2), ("cost 1.5\ncost 0.1", 1.5)],
                         ids=["negative", "falling"])
def test_reported_cost_cannot_free_budget(lab, prompt, charged):
    lab.create(draft(prompt, reserve_usd=2), max_usd=3)
    lab.run()
    assert lab.store.snapshot("c")["charged_usd"] == charged


def test_attempt_limit_and_pause_refuse_new_attempts(lab):
    lab.create(draft("error no"), max_attempts=1)
    lab.store.pause("c", True)
    with pytest.raises(Refused, match="paused"):
        lab.run()
    lab.store.pause("c", False)
    lab.run()
    with pytest.raises(Refused, match="reached 1 attempts"):
        lab.run(retry=True)


@pytest.mark.parametrize("feature, call", [("resume", "resume"), ("load", "load")])
def test_resume_keeps_the_session_and_ignores_replayed_history(lab, feature, call):
    lab.create(draft("say new\ncost 0.5\nstop max_tokens"), features=[feature])
    lab.run()
    session = lab.task()["attempts"][0]["session_id"]
    lab.run(retry=True, resume=True)
    second = lab.task()["attempts"][1]
    assert (second["session_id"], second["resumes"]) == (session, f"{TASK}#1")
    assert lab.lines(call) == [f"{call} {session}"]
    assert lab.store.artifact(second["reply_sha256"]).read_text() == "new"
    assert lab.events("tool_call") == []
    # The agent reports a cumulative 0.5 both times, so the second attempt added nothing.
    assert lab.store.snapshot("c")["charged_usd"] == 0.5


def test_resume_is_refused_without_the_capability_or_with_another_agent(lab):
    lab.create(draft("error no"))
    lab.run()
    _, state, reason = lab.run(retry=True, resume=True)
    assert state == State.FAILED and "cannot resume" in reason
    assert len(lab.lines("prompt")) == 1
    with pytest.raises(Refused, match="Only the agent"):
        lab.run(retry=True, resume=True, agent="other")
    assert lab.run(retry=True, agent="other")[1] == State.FAILED


@pytest.mark.parametrize("feature, reason", [
    ("future", "speaks ACP version 99"), ("login", "refused to start a session"),
], ids=["version", "login"])
def test_an_agent_that_cannot_start_uses_no_attempt(lab, feature, reason):
    lab.create(draft("say hi", reserve_usd=1), features=[feature], max_usd=1, max_attempts=1)
    assert not asyncio.run(run_campaign(lab.store, "c", acp_agent))
    assert reason in lab.task()["attempts"][0]["reason"]
    assert lab.task()["status"] == "ready"
    assert lab.store.snapshot("c")["charged_usd"] == 0


def test_success_requires_fresh_outputs_inside_the_workspace(lab):
    lab.create(draft("say nothing written", outputs=["a.txt"]))
    _, state, reason = lab.run()
    assert state == State.FAILED and "a.txt is missing" in reason
    secret = lab.root / "secret"
    secret.write_text("x")
    (lab.root / "draft/a.txt").symlink_to(secret)
    with pytest.raises(Refused, match="already exist"):
        lab.run(retry=True)


def test_changed_input_is_refused(lab):
    lab.create(draft("write a.txt one", outputs=["a.txt"]),
               {"id": "check", "prompt": "say hi", "depends_on": ["draft"], "workspace": "draft"})
    lab.run()
    (lab.root / "draft/a.txt").write_text("two")
    _, state, reason = lab.run("c/main/check")
    assert state == State.FAILED and "differs from the version" in reason
    assert len(lab.lines("prompt")) == 1


def test_two_controllers_cannot_run_the_same_task_or_workspace(lab):
    lab.create(draft("say hi"), {"id": "b", "prompt": "say b", "workspace": "draft"})
    with lab.store.lock(TASK):
        with pytest.raises(Refused, match="still running"):
            lab.run()
        lab.store.start(TASK)
        with pytest.raises(Refused, match="is using workspace"):
            lab.run("c/main/b")


def test_plan_rejects_unsafe_or_ambiguous_work(lab):
    with pytest.raises(ValueError, match="must be a relative path"):
        lab.create(draft("x", outputs=["../a"]))
    with pytest.raises(ValueError, match="declared earlier"):
        lab.create(draft("x", depends_on=["later"]))
    with pytest.raises(ValueError, match="would overwrite"):
        lab.create(draft("x", outputs=["a"]),
                   {"id": "b", "prompt": "x", "depends_on": ["draft"], "outputs": ["a"]})
    with pytest.raises(ValueError, match="needs reserve_usd"):
        lab.create(draft("x"), max_usd=1)
    (lab.root / "broken.yaml").write_text("id: [")
    with pytest.raises(ValueError, match="not valid YAML"):
        load_plan(lab.root / "broken.yaml")
    lab.store = Store(lab.root / "draft/store")
    with pytest.raises(Refused, match="inside the workspace"):
        lab.create(draft("x"))


def test_cli_creates_runs_and_reports(lab, monkeypatch):
    lab.create(draft("write a.txt x", outputs=["a.txt"]))
    monkeypatch.chdir(lab.root)

    def call(*arguments):
        return CliRunner().invoke(app, ["campaign", *arguments])

    assert call("run", "c").exit_code == 2  # No store at the default path.
    assert call("create", "plan.yaml").exit_code == 0
    assert call("create", "plan.yaml").exit_code == 2
    result = call("run", "c")
    assert result.exit_code == 0 and f"{TASK}#1: succeeded" in result.output
    view = json.loads(call("status", "c", "--json").output)
    assert view["tasks"][0]["status"] == "succeeded"
    assert [e["kind"] for e in view["events"]] == [
        "created", "starting", "session", "running", "ended"]
    assert "Attempts without a reported cost: 1" in call("status", "c").output
    assert call("cancel", TASK).exit_code == 2
