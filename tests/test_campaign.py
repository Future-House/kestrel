"""Campaigns run against a scripted ACP agent process; no model is called."""

import asyncio
import contextlib
import json
import os
import re
import signal
import sqlite3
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
    # The agent reports 0.5 both times. It may have spent that again, so both count.
    assert lab.store.snapshot("c")["charged_usd"] == 1.0
    assert [a["cost_at_most"] for a in lab.task()["attempts"]] == [False, True]


@pytest.mark.parametrize("second, charged, at_most", [
    ("cost 0.6", 1.0, True), ("cost 0.1", 0.5, False), ("cost 0.1\ncost 0.6", 1.0, True),
], ids=["higher", "lower", "passes_the_first"])
def test_a_resumed_session_is_never_undercharged(lab, second, charged, at_most):
    """Some agents count from zero again when a session resumes, as Claude Code's does."""
    lab.create(draft("cost 0.4\nerror no", reserve_usd=2), features=["resume"], max_usd=9)
    lab.run()
    lab.run(retry=True, resume=True, message=second)
    assert lab.store.snapshot("c")["charged_usd"] == pytest.approx(charged)
    assert lab.task()["attempts"][1]["cost_at_most"] is at_most
    assert lab.store.snapshot("c")["attempts_without_cost"] == 0


def test_a_resumed_session_is_stopped_at_its_reservation(lab):
    lab.create(draft("cost 0.9\nerror no", reserve_usd=1), features=["resume"], max_usd=9,
               attempt_seconds=5)
    lab.run()
    _, state, reason = lab.run(retry=True, resume=True, message="cost 1.5\nwait")
    assert state == State.FAILED and "passed the $1.00 reservation" in reason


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


def quote_check(lab, **requirement):
    """A project that compares the task's quote.json with a source kept beside the project."""
    folder = lab.root / "checks"
    folder.mkdir(exist_ok=True)
    (folder / "source.txt").write_text("The study kept 32 records.")
    (folder / "check.json").write_text(json.dumps({
        "schema_version": "kestrel.verification_project/v1", "objective": "Check the quote",
        "protocol": {"id": "quote", "version": 1, "requirements": [{
            "id": "verbatim", "obligation": "The quote is verbatim.", "applies_to": "citation",
            "verifier": "exact_quote/v1", **requirement}]},
        "subjects": [{"id": "count", "kind": "citation",
                      "evidence": {"citation": "quote.json", "source": "source.txt"}}],
    }))
    return "checks/check.json"


GOOD = 'write quote.json {"quote": "kept 32 records"}'
BAD = 'write quote.json {"quote": "kept 33 records"}'
NEXT = {"id": "next", "prompt": "write done.txt x", "depends_on": ["draft"]}


def gated(lab, prompt, **fields):
    return draft(prompt, outputs=["quote.json"], check=quote_check(lab), **fields)


def test_passed_check_releases_the_dependent_task(lab):
    lab.create(gated(lab, GOOD), dict(NEXT))
    assert asyncio.run(run_campaign(lab.store, "c", acp_agent))
    checked = lab.task()["attempts"][0]["checked"]
    assert (checked["status"], checked["unsettled"]) == ("complete", [])
    report = json.loads(lab.store.artifact(checked["report_sha256"]).read_text())
    assert report["findings"][0]["status"] == "passed"


def test_failed_check_holds_the_dependent_task_until_a_retry_passes(lab):
    lab.create(gated(lab, BAD), dict(NEXT))
    assert not asyncio.run(run_campaign(lab.store, "c", acp_agent))
    assert (lab.task()["status"], lab.task("next")["status"]) == ("held", "blocked")
    assert lab.task()["attempts"][0]["state"] == "succeeded"  # The turn itself did succeed.
    assert not asyncio.run(run_campaign(lab.store, "c", acp_agent))
    assert len(lab.lines("prompt")) == 1
    with pytest.raises(Refused, match="is blocked"):
        lab.run("c/main/next")
    status = CliRunner().invoke(app, ["campaign", "status", "c", "--store", str(lab.store.root)])
    assert "count / verbatim: failed" in status.output and "Check report:" in status.output
    # The scripted agent repeats itself, so a retry is held again rather than released.
    (lab.root / "draft/quote.json").unlink()
    _, state, reason = lab.run(retry=True)
    assert state == State.SUCCEEDED and "count / verbatim: failed" in reason
    assert lab.task()["status"] == "held"


def test_recorded_check_does_not_hold_the_dependent_task(lab):
    lab.create(gated(lab, BAD, on_failed_check="record"), dict(NEXT))
    assert asyncio.run(run_campaign(lab.store, "c", acp_agent))
    assert lab.task()["attempts"][0]["checked"]["status"] == "incomplete"
    assert lab.events("checked")[0]["data"]["unsettled"] == ["count / verbatim: failed"]


def test_agent_cannot_change_the_check_or_its_reference(lab):
    lab.create(gated(
        lab, BAD + "\nwrite source.txt kept 33 records"
        "\nwrite ../checks/source.txt kept 33 records\nwrite ../checks/check.json {}"
    ))
    lab.run()
    assert (lab.root / "checks/check.json").read_text() == "{}"
    assert lab.task()["status"] == "held"


@pytest.mark.parametrize("prompt", ["write quote.json not json", GOOD + " " * 1_100_000],
                         ids=["malformed", "too_large"])
def test_output_that_cannot_be_checked_is_held(lab, prompt):
    lab.create(gated(lab, prompt))
    lab.run()
    assert lab.task()["status"] == "held"


def test_check_with_a_damaged_reference_is_held(lab):
    lab.create(gated(lab, GOOD))
    [source] = [p for p in (lab.store.root / "artifacts").rglob("*") if p.is_file()]
    source.write_text("kept 32 records, edited")
    assert "could not run" in lab.run()[2]
    assert lab.task()["status"] == "held"


def test_controller_killed_during_the_check_leaves_no_unchecked_success(lab):
    lab.create(gated(lab, BAD), dict(NEXT))
    subprocess.run([sys.executable, "-c", KILL, str(lab.store.root), "_check", "after"], timeout=30)
    for _ in range(100):
        if lab.store.recover():
            break
        time.sleep(0.05)
    assert lab.task()["status"] == "unknown" and lab.events("checked") == []
    # A person who resolves the attempt as succeeded does not bypass its check.
    lab.store.finish(f"{TASK}#1", State.SUCCEEDED, by="Reviewer", reason="The file is complete.")
    assert (lab.task()["status"], lab.task("next")["status"]) == ("held", "blocked")


def test_plan_rejects_a_check_that_could_not_hold_anything(lab):
    path = quote_check(lab, level="recommended")
    with pytest.raises(ValueError, match="could never fail"):
        lab.create(draft("x", outputs=["quote.json"], check=path))
    path = quote_check(lab, verifier="missing/v1")
    with pytest.raises(ValueError, match="unknown verifiers: missing/v1"):
        lab.create(draft("x", outputs=["quote.json"], check=path))
    path = quote_check(lab)
    with pytest.raises(ValueError, match="none of the outputs"):
        lab.create(draft("x", outputs=["other.json"], check=path))
    (lab.root / "checks/source.txt").unlink()
    with pytest.raises(ValueError, match=r"source\.txt for task draft is not one"):
        lab.create(draft("x", outputs=["quote.json"], check=path))
    with pytest.raises(ValueError, match="without a check"):
        lab.create(draft("x", on_failed_check="record"))


def test_abandoned_investigation_keeps_its_reason_and_can_reopen(lab, monkeypatch):
    lab.create(draft("error no"), {"id": "b", "prompt": "say b"})
    lab.run()

    def call(command, *options):
        store = ["--store", str(lab.store.root)]
        return CliRunner().invoke(app, ["campaign", command, "c/main", "--by", "Reviewer",
                                        "--reason", "The assay is unusable.", *options, *store])

    condition = ["--reopen-when", "A new assay exists."]
    monkeypatch.setenv("KESTREL_AGENT_SESSION", "1")
    assert call("abandon", *condition).exit_code == 2
    monkeypatch.delenv("KESTREL_AGENT_SESSION")
    assert call("reopen").exit_code == 2
    assert call("abandon", "--reopen-when", " ").exit_code == 2
    assert call("abandon", *condition).exit_code == 0
    assert call("abandon", *condition).exit_code == 2
    kept = lab.store.snapshot("c")["investigations"][0]["abandoned"]
    assert (kept["by"], kept["reason"], kept["reopen_when"]) == (
        "Reviewer", "The assay is unusable.", "A new assay exists.")
    assert (lab.task()["status"], lab.task("b")["status"]) == ("failed", "abandoned")
    with pytest.raises(Refused, match="is abandoned"):
        lab.run(retry=True)
    assert asyncio.run(run_campaign(lab.store, "c", acp_agent))  # Nothing is left to run.
    assert len(lab.lines("prompt")) == 1
    status = CliRunner().invoke(app, ["campaign", "status", "c", "--store", str(lab.store.root)])
    assert "Reopen when: A new assay exists." in status.output
    assert call("reopen").exit_code == 0
    assert lab.events("abandoned")[0]["data"]["reason"] == "The assay is unusable."
    assert lab.run("c/main/b")[1] == State.SUCCEEDED


def test_active_attempt_prevents_abandoning(lab):
    lab.create(draft("say hi"))
    with lab.store.lock(TASK):
        lab.store.start(TASK)
        with pytest.raises(Refused, match="Cancel it first"):
            lab.store.abandon("c/main", by="Reviewer", reason="x", reopen_when="y")


def test_upgrade_corrects_the_cost_of_resumed_sessions(lab):
    lab.create(draft("cost 0.4\nerror no", reserve_usd=2), features=["resume"], max_usd=9)
    lab.run()
    lab.run(retry=True, resume=True, message="cost 0.6")
    db = sqlite3.connect(lab.store.path)
    db.execute("UPDATE attempts SET cost_usd = 0.2 WHERE resumes IS NOT NULL")  # As version 3 did.
    db.execute("ALTER TABLE tasks DROP COLUMN model")
    db.execute("ALTER TABLE tasks DROP COLUMN optional_outputs")
    db.execute("PRAGMA user_version = 3")
    db.commit()
    db.close()
    assert lab.store.open().snapshot("c")["charged_usd"] == pytest.approx(1.0)


@pytest.mark.parametrize("version", [1, 2, 5])
def test_older_store_is_upgraded_with_its_history(lab, version):
    lab.create(draft("say hi"))
    lab.run()
    db = sqlite3.connect(lab.store.path)
    db.execute("ALTER TABLE tasks DROP COLUMN optional_outputs")
    if version < 5:
        db.execute("ALTER TABLE campaigns DROP COLUMN proposal")
        db.execute("ALTER TABLE tasks DROP COLUMN model")
    if version == 1:
        db.executescript("""
            ALTER TABLE tasks DROP COLUMN gate;
            ALTER TABLE attempts DROP COLUMN checked;
            ALTER TABLE investigations DROP COLUMN abandoned;
        """)
    db.execute(f"PRAGMA user_version = {version}")
    db.close()
    lab.store.open()
    assert lab.task()["status"] == "succeeded" and lab.task()["optional_outputs"] == []
    assert [e["kind"] for e in lab.store.events("c")][-1] == "ended"
    lab.store.abandon("c/main", by="Reviewer", reason="x", reopen_when="y")


def test_two_controllers_cannot_run_the_same_task_or_workspace(lab):
    lab.create(draft("say hi"), {"id": "b", "prompt": "say b", "workspace": "draft"})
    with lab.store.lock(TASK):
        with pytest.raises(Refused, match="still running"):
            lab.run()
        lab.store.start(TASK)
        with pytest.raises(Refused, match="is using workspace"):
            lab.run("c/main/b")


def overlap(lab):
    """The most attempts that were in progress at the same time."""
    most = now = 0
    for event in lab.store.events("c"):
        now += {"running": 1, "ended": -1}.get(event["kind"], 0)
        most = max(most, now)
    return most


def test_independent_tasks_run_at_once_and_a_dependent_task_waits(lab):
    ready = lab.root / "ready"
    lab.create(
        *({"id": name, "prompt": f"meet {ready} 2\nwrite {name}.txt x", "outputs": [f"{name}.txt"]}
          for name in ("a", "b")),
        {"id": "join", "prompt": "write done.txt x", "depends_on": ["a", "b"]},
        max_parallel=2, attempt_seconds=20,
    )
    assert asyncio.run(run_campaign(lab.store, "c", acp_agent))
    assert overlap(lab) == 2
    assert len(lab.lines("prompt")) == 3
    kinds = [(e["subject"], e["kind"]) for e in lab.store.events("c")]
    assert kinds.index(("c/main/join#1", "starting")) > max(
        kinds.index((f"c/main/{name}#1", "ended")) for name in ("a", "b"))


def test_a_run_never_exceeds_its_parallel_limit(lab):
    lab.create(*({"id": name, "prompt": "pause 0.3"} for name in "abcd"), max_parallel=2)
    assert asyncio.run(run_campaign(lab.store, "c", acp_agent))
    assert overlap(lab) == 2


def test_tasks_that_share_a_workspace_or_a_budget_take_turns(lab):
    said = []
    lab.create({"id": "a", "prompt": "pause 0.3\ncost 0.1", "reserve_usd": 1},
               {"id": "b", "prompt": "cost 0.1", "reserve_usd": 1, "workspace": "a"},
               {"id": "d", "prompt": "cost 0.1", "reserve_usd": 1},
               {"id": "e", "prompt": "cost 0.1", "reserve_usd": 5},
               max_parallel=4, max_usd=1.5)
    assert not asyncio.run(run_campaign(lab.store, "c", acp_agent, lambda *r: said.append(r)))
    assert overlap(lab) == 1
    assert [(r[0], r[1]) for r in said if r[1] == "refused"] == [("c/main/e", "refused")]
    assert lab.store.snapshot("c")["charged_usd"] == pytest.approx(0.3)


def test_stopping_a_parallel_run_settles_every_attempt(lab):
    lab.create(*({"id": name, "prompt": "wait"} for name in "ab"), max_parallel=2)

    async def interrupt():
        run = asyncio.create_task(run_campaign(lab.store, "c", acp_agent))
        while len(lab.lines("prompt")) < 2:
            await asyncio.sleep(0.02)
        assert lab.store.is_running("c")
        run.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await run

    asyncio.run(asyncio.wait_for(interrupt(), 30))
    assert [lab.task(name)["status"] for name in "ab"] == ["unknown", "unknown"]
    assert not lab.store.is_running("c")


def test_log_keeps_messages_and_actions_in_order(lab):
    lab.create(draft("say first\ntool Search\nsay second"))
    lab.run()
    said = [e["data"].get("text") or e["data"].get("title") for e in lab.store.events("c")
            if e["kind"] in ("message", "tool_call")]
    assert said == ["first", "Search", "second"]
    seq = lab.events("message")[0]["seq"]
    assert next(e["seq"] for e in lab.store.events("c", after=seq)) > seq


def test_a_message_corrects_a_held_task_in_the_same_session(lab):
    lab.create(gated(lab, BAD), features=["resume"])
    lab.run()
    assert lab.events("session")[0]["data"]["can_resume"] is True
    lab.run(retry=True, resume=True, message=GOOD)
    assert lab.task()["status"] == "succeeded"
    assert lab.events("starting")[1]["data"]["prompt"] == GOOD


def test_a_task_uses_the_model_that_its_plan_names(lab):
    lab.create(draft("error no", model="small"), {"id": "plain", "prompt": "say hi"},
               features=["models", "resume"])
    lab.run()
    lab.run("c/main/plain")
    lab.run(retry=True, resume=True)
    assert lab.lines("set") == ["set m small"] * 2  # A resumed session is set again.
    sessions = [e["data"] for e in lab.events("session")]
    assert [s["model"] for s in sessions] == ["small", "default", "small"]
    assert [m["value"] for m in sessions[0]["models"]] == ["default", "large", "small"]
    assert sessions[0]["permission_mode"] == "auto"  # Its own, because no plan promised denials.


@pytest.mark.parametrize("features, model, reason", [
    (["models"], "huge", "does not offer the model huge. It offers default, large, small"),
    ([], "small", "does not let Kestrel choose"),
    (["models", "stubborn"], "small", "did not switch"),
], ids=["unknown", "no_choice", "ignored"])
def test_a_model_that_cannot_be_used_costs_nothing(lab, features, model, reason):
    lab.create(draft("say hi", model=model), features=features)
    _, state, said = lab.run()
    assert state == State.FAILED and reason in said
    assert lab.lines("prompt") == [] and lab.task()["status"] == "ready"


def test_old_outputs_are_set_aside_and_kept(lab):
    lab.create(gated(lab, BAD))
    lab.run()
    with pytest.raises(Refused, match="Outputs already exist"):
        lab.run(retry=True)
    lab.run(retry=True, set_aside=True, message=GOOD)
    assert lab.task()["status"] == "succeeded"
    moved = lab.events("starting")[1]["data"]["set_aside"]
    assert "33" in (Path(moved["folder"]) / "quote.json").read_text()


def test_a_task_succeeds_without_an_optional_file_and_says_so(lab):
    lab.create(draft("write report.md x", outputs=["report.md"],
                     optional_outputs=["figure.png", "table.csv"]),
               {"id": "next", "prompt": "say hi", "depends_on": ["draft"]})
    _, state, said = lab.run()
    assert (state, said) == (State.SUCCEEDED, "Missing: figure.png, table.csv.")
    assert lab.task()["optional_outputs"] == ["figure.png", "table.csv"]
    assert lab.run("c/main/next")[1:] == (State.SUCCEEDED, None)
    shown = CliRunner().invoke(app, ["campaign", "status", "c", "--store", str(lab.store.root)])
    assert f"{TASK}: succeeded. Missing: figure.png, table.csv." in shown.output


def test_an_optional_file_that_was_made_is_archived_and_delivered(lab):
    lab.create(draft("write report.md x\nwrite figure.png y", outputs=["report.md"],
                     optional_outputs=["figure.png"]),
               {"id": "next", "prompt": "say hi", "depends_on": ["draft"]})
    assert lab.run()[1:] == (State.SUCCEEDED, None)
    handoff = lab.task()["attempts"][0]["handoff"]
    assert [item["name"] for item in handoff["outputs"]] == ["report.md", "figure.png"]
    lab.run("c/main/next")
    assert (lab.root / "next/figure.png").read_text() == "y"


def test_an_optional_file_does_not_replace_a_required_one(lab):
    lab.create(draft("write figure.png y", outputs=["report.md"], optional_outputs=["figure.png"]))
    _, state, said = lab.run()
    assert state == State.FAILED and "report.md is missing" in said


def test_an_optional_file_outside_the_workspace_is_refused(lab):
    lab.create(draft("say hi", optional_outputs=["figure.png"]))
    (lab.root / "secret.txt").write_text("secret")
    # A link made after the attempt starts, as an agent could make one.
    lab.store.place_inputs = lambda attempt: (
        (lab.root / "draft/figure.png").symlink_to(lab.root / "secret.txt"))
    _, state, said = lab.run()
    assert state == State.FAILED and "not a file inside" in said


def test_an_old_optional_file_cannot_pass_for_a_new_one(lab):
    lab.create(draft("write figure.png old", outputs=["report.md"],
                     optional_outputs=["figure.png"]))
    assert lab.run()[1] == State.FAILED
    with pytest.raises(Refused, match=r"Outputs already exist.*figure\.png"):
        lab.run(retry=True)
    with lab.store.transaction() as db:
        db.execute("UPDATE tasks SET prompt = 'write report.md x'")
    assert lab.run(retry=True, set_aside=True)[1:] == (State.SUCCEEDED, "Missing: figure.png.")
    moved = lab.events("starting")[1]["data"]["set_aside"]
    assert (Path(moved["folder"]) / "figure.png").read_text() == "old"


def test_a_check_cannot_rely_on_an_optional_file(lab):
    path = quote_check(lab)
    (lab.root / "checks/quote.json").write_text("{}")  # Must not stand in for the missing file.
    optional = {"outputs": ["a.txt"], "optional_outputs": ["quote.json"]}
    with pytest.raises(ValueError, match=r"quote\.json, which may be missing"):
        lab.create(draft("x", check=path, **optional))
    text = (lab.root / "checks/check.json").read_text()
    (lab.root / "checks/check.json").write_text(text.replace("source.txt", "b.txt"))
    with pytest.raises(ValueError, match=r"b\.txt, which may be missing"):
        lab.create(draft("x", optional_outputs=["b.txt"]),
                   {"id": "b", "prompt": "x", "depends_on": ["draft"],
                    "outputs": ["quote.json"], "check": path})


def test_plan_rejects_unsafe_or_ambiguous_work(lab):
    with pytest.raises(ValueError, match="must be a relative path"):
        lab.create(draft("x", optional_outputs=["../a"]))
    with pytest.raises(ValueError, match="declares an output twice"):
        lab.create(draft("x", outputs=["a"], optional_outputs=["a"]))
    with pytest.raises(ValueError, match="would overwrite"):
        lab.create(draft("x", optional_outputs=["a"]),
                   {"id": "b", "prompt": "x", "depends_on": ["draft"], "outputs": ["a"]})
    with pytest.raises(ValueError, match="would overwrite"):
        lab.create(draft("x", outputs=["a"]),
                   {"id": "b", "prompt": "x", "depends_on": ["draft"], "optional_outputs": ["a"]})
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
