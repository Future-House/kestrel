"""Contract: watch labllm tasks against a plan without affecting them, and record each change once.

Failure modes covered: a pass hidden by a wrong model, an unknown spend read as zero, a stop
without its recovery, a missing or unreadable task taken for a pass, repeated findings, and a read
that makes the writing process fail.
"""

import hashlib
import json
import os
import socket
import sqlite3
import subprocess
import sys
import textwrap
import time
from datetime import UTC, datetime, timedelta

import pytest
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.integrations.labllm_tasks import APPLICATION_ID, LAYOUT
from kestrel.integrations.labllm_watch import REGISTRY, Watcher
from kestrel.reports.model_comparison import ModelComparison
from kestrel.verification import Project, Status, audit

# The layout labllm writes, as `PRAGMA user_version` 3.
SCHEMA = f"""
CREATE TABLE passes (pass_id INTEGER PRIMARY KEY, meter TEXT NOT NULL, kind TEXT NOT NULL,
  kind_version TEXT NOT NULL, label TEXT NOT NULL, models TEXT NOT NULL, ceiling_usd REAL NOT NULL,
  off_peak_only INTEGER NOT NULL, repo_version TEXT NOT NULL, labllm_version TEXT NOT NULL,
  stopped TEXT, spent_usd REAL, first_cost_usd REAL, requests INTEGER, cache_hits INTEGER,
  note TEXT);
CREATE TABLE outcomes (kind TEXT NOT NULL, key TEXT NOT NULL,
  pass_id INTEGER NOT NULL REFERENCES passes, ending TEXT NOT NULL, inputs_tag TEXT, answer TEXT,
  reason TEXT, spent_usd REAL, first_cost_usd REAL, requests INTEGER, cache_hits INTEGER,
  usage TEXT, seconds REAL, PRIMARY KEY (kind, key, pass_id));
CREATE TABLE checks (kind TEXT NOT NULL, key TEXT NOT NULL, pass_id INTEGER NOT NULL,
  seq INTEGER NOT NULL, name TEXT NOT NULL, message TEXT, PRIMARY KEY (kind, key, pass_id, seq));
PRAGMA application_id={APPLICATION_ID};
PRAGMA user_version={LAYOUT};
"""
CASES = ["a", "b", "c"]
START = datetime(2026, 1, 1, tzinfo=UTC)


class Task:
    """Writes a synthetic task the way labllm does."""

    def __init__(self, folder):
        self.folder = folder
        folder.mkdir(parents=True)
        self.path = folder / "state.sqlite"
        self.sql = sqlite3.connect(self.path, isolation_level=None)
        self.sql.executescript(SCHEMA)

    def start(self, *, writer="x/large", judge="x/judge", version="1", ceiling=1.0, repo="r1"):
        models = {
            role: dict(zip(("provider", "name"), model.split("/"), strict=True))
            for role, model in (("writer", writer), ("judge", judge))
        }
        return self.sql.execute(
            "INSERT INTO passes (meter, kind, kind_version, label, models, ceiling_usd, "
            "off_peak_only, repo_version, labllm_version) VALUES ('m','read',?,'l',?,?,0,?,'v')",
            (version, json.dumps(models), ceiling, repo),
        ).lastrowid

    def record(self, number, key, ending="settled", *, spent=0.1, reason=None, checks=()):
        self.sql.execute(
            "INSERT INTO outcomes (kind, key, pass_id, ending, answer, reason, spent_usd) "
            "VALUES ('read',?,?,?,'\"private answer\"',?,?)",
            (key, number, ending, reason, spent),
        )
        for i, (name, message) in enumerate(checks):
            self.sql.execute(
                "INSERT INTO checks VALUES ('read',?,?,?,?,?)", (key, number, i, name, message)
            )

    def end(self, number, *, stopped=None, spent=0.3):
        self.sql.execute(
            "UPDATE passes SET stopped=?, spent_usd=? WHERE pass_id=?", (stopped, spent, number)
        )

    def complete(self, **start):
        number = self.start(**start)
        for case in CASES:
            self.record(number, case, checks=[("agrees", None)])
        self.end(number)

    def hold(self, pid=None):
        holder = {"user": "u", "pid": pid or os.getpid(), "host": socket.gethostname()}
        (self.folder / "state.holder").write_text(json.dumps(holder))

    def release(self):
        (self.folder / "state.holder").unlink()


@pytest.fixture
def study(tmp_path):
    return Study(tmp_path)


class Study:
    def __init__(self, root):
        self.root, self.time = root, START
        (root / "registration.md").write_text("registered\n")
        self.plan = {
            "schema_version": "kestrel.task_watch/v1",
            "objective": "Compare two synthetic writers",
            "kind": "read",
            "kind_version": "1",
            "cases": CASES,
            "arms": {"large": self.arm("large")},
            "allowed_models": {"judge": ["x/judge"]},
            "stall_after_seconds": 60,
            "registration": {
                "path": "registration.md",
                "sha256": hashlib.sha256(b"registered\n").hexdigest(),
            },
        }

    def arm(self, name, replicates=1):
        return {
            "models": {"writer": f"x/{name}", "judge": "x/judge"},
            "tasks": [f"{name}-{i}" for i in range(1, replicates + 1)],
            "ceiling_usd_per_pass": 1.0,
        }

    def task(self, name="large-1"):
        return Task(self.root / name)

    def watcher(self, **options):
        path = self.root / "plan.json"
        path.write_text(json.dumps(self.plan))
        return Watcher(path, self.root / "out", figures=False, now=lambda: self.time, **options)

    def poll(self, **options):
        """One poll by a new watcher, as after a restart. Returns the changes by requirement."""
        watcher = self.watcher(**options)
        try:
            return {
                (c.finding.subject_id, c.finding.requirement.id): c.finding for c in watcher.poll()
            }
        finally:
            watcher.close()

    def current(self):
        report = json.loads((self.root / "out" / "audit.json").read_text())
        return {(f["subject_id"], f["requirement"]["id"]): f for f in report["findings"]}


def test_a_finished_run_passes_and_its_saved_snapshots_audit_the_same(study):
    study.task().complete()
    found = study.poll()
    assert found["large-r1", "cases-ended"].status is Status.PASSED
    assert found["large-r1 results", "endings-reviewed"].status is Status.PASSED
    out = study.root / "out"
    assert "private answer" not in "".join(p.read_text() for p in out.rglob("*.json*"))
    project = Project.model_validate_json((out / "kestrel.verify.json").read_bytes())
    again = {(f.subject_id, f.requirement.id): f for f in audit(project, out, REGISTRY).findings}
    assert {k: (f.status, f.detail) for k, f in again.items()} == {
        k: (f.status, f.detail) for k, f in found.items()
    }


def test_wrong_models_fail_and_a_restricted_role_names_its_limit(study):
    study.task().complete(writer="x/other", judge="x/chat")
    finding = study.poll()["large-r1", "planned-models"]
    assert finding.status is Status.FAILED
    assert "x/chat as judge, which is restricted to x/judge" in finding.detail
    assert "x/other as writer, and the plan names x/large" in finding.detail


def test_a_plan_may_not_break_its_own_restriction(study):
    study.plan["arms"]["large"]["models"]["judge"] = "x/chat"
    with pytest.raises(ValueError, match="does not allow"):
        study.watcher()


def test_a_ceiling_stop_is_reported_with_its_recovery(study):
    task = study.task()
    task.hold()
    first = task.start(ceiling=0.5)
    task.record(first, "a")
    task.record(first, "b", "unfinished", reason="ceiling_reached: x")
    task.record(first, "c", "unfinished", reason="ceiling_reached: x")
    task.end(first, stopped="ceiling_reached", spent=0.4)
    task.release()
    stopped = study.poll()
    assert stopped["large-r1", "passes-complete"].status is Status.FAILED
    assert "ceiling_reached" in stopped["large-r1", "passes-complete"].detail
    assert "b (unfinished), c (unfinished)" in stopped["large-r1", "cases-ended"].detail

    second = task.start()
    task.record(second, "a")
    task.record(second, "b", "unsettled", checks=[("agrees", "a quote"), ("complete", None)])
    task.record(second, "c", "refused", reason="no text")
    task.end(second)
    later = study.poll()
    recovered = later["large-r1", "passes-complete"]
    assert recovered.status is Status.PASSED
    assert "Pass 1 stopped with ceiling_reached." in recovered.detail
    assert "Pass 2 then gave 3 of the 3" in recovered.detail
    assert later["large-r1", "cases-ended"].status is Status.PASSED
    endings = later["large-r1 results", "endings-reviewed"]
    assert endings.status is Status.REQUIRES_REVIEW
    assert "Refused: c." in endings.detail and "Unsettled: b." in endings.detail
    checks = later["large-r1 results", "answer-checks"]
    assert "b failed agrees in pass 2" in checks.detail and "complete" not in checks.detail


def test_spend_is_unknown_until_recorded_and_checked_against_both_ceilings(study):
    task = study.task()
    task.hold()
    number = task.start()
    task.record(number, "a", spent=0.0)
    spend = study.poll()["large-r1", "spend-within-ceiling"]
    assert spend.status is Status.PENDING
    assert "unknown" in spend.detail and "$0" not in spend.detail

    task.record(number, "b", spent=1.2)
    spend = study.poll()["large-r1", "spend-within-ceiling"]
    assert spend.status is Status.FAILED and "at least $1.2000" in spend.detail


def test_a_pass_allowed_more_than_the_plan_fails(study):
    study.task().complete(ceiling=5.0)
    finding = study.poll()["large-r1", "spend-within-ceiling"]
    assert finding.status is Status.FAILED and "was allowed $5" in finding.detail


def test_unexpected_cases_and_a_dead_process_are_harness_findings(study):
    task = study.task()
    gone = subprocess.Popen([sys.executable, "-c", ""])
    gone.wait()
    task.hold(pid=gone.pid)
    task.record(task.start(), "z")
    found = study.poll()
    assert "Cases outside the plan: z." in found["large-r1", "cases-ended"].detail
    assert "a (not run)" in found["large-r1", "cases-ended"].detail
    assert "recorded no end" in found["large-r1", "passes-complete"].detail
    assert found["large-r1", "spend-within-ceiling"].status is Status.UNVERIFIED


def test_a_quiet_held_task_is_possibly_stalled_until_it_moves(study):
    task = study.task()
    task.hold()
    number = task.start()
    task.record(number, "a")
    study.poll()
    study.time += timedelta(seconds=61)
    finding = study.poll()["large-r1", "progress"]
    assert finding.status is Status.REQUIRES_REVIEW
    assert finding.detail.startswith("Possibly stalled")
    study.time += timedelta(seconds=61)
    assert study.poll() == {}
    task.record(number, "b")
    assert study.poll()["large-r1", "progress"].status is Status.PASSED


def test_registration_order_needs_a_poll_before_any_outcome(study):
    study.poll()
    task = study.task()
    task.complete()
    study.time += timedelta(hours=1)
    study.poll()
    order = study.current()["study", "registration-order"]
    assert order["status"] == "passed" and "2026-01-01T00:00:00" in order["detail"]

    (study.root / "registration.md").write_text("edited\n")
    assert study.poll()["study", "registration-digest"].status is Status.FAILED


def test_registration_order_cannot_be_established_after_outcomes(study):
    study.task().complete()
    order = study.poll()["study", "registration-order"]
    assert order.status is Status.UNVERIFIED
    assert "cannot be established" in order.detail


def test_version_differences_between_tasks_are_reported(study):
    study.plan["arms"]["small"] = study.arm("small")
    study.task().complete()
    study.task("small-1").complete(writer="x/small", repo="r2")
    finding = study.poll()["study", "versions-agree"]
    assert finding.status is Status.REQUIRES_REVIEW
    assert "repo_version is r1 in large-r1, r2 in small-r1." in finding.detail


def test_a_restart_repeats_nothing_and_drops_a_torn_line(study):
    study.task().complete()
    assert study.poll()
    log = study.root / "out" / "findings.jsonl"
    whole = log.read_bytes()
    assert study.poll() == {}
    assert log.read_bytes() == whole

    lines = whole.splitlines(keepends=True)
    log.write_bytes(b"".join(lines[:-1]) + lines[-1][:40])
    assert len(study.poll()) == 1
    assert log.read_bytes().count(b"\n") == len(lines)


def test_the_output_directory_belongs_to_one_plan_and_one_watcher(study):
    study.task().complete()
    first = study.watcher()
    with pytest.raises(ValueError, match="Another watcher"):
        study.watcher()
    first.close()
    study.plan["stall_after_seconds"] = 61
    with pytest.raises(ValueError, match="different plan"):
        study.watcher()
    path = study.root / "plan.json"
    with pytest.raises(ValueError, match="outside every task"):
        Watcher(path, study.root / "large-1" / "out")
    with pytest.raises(ValueError, match="not a watch directory"):
        Watcher(path, study.root)


def test_a_late_busy_unknown_or_deleted_task_is_never_a_pass(study):
    assert study.poll()["large-r1", "task-readable"].status is Status.PENDING
    task = study.task()
    task.complete()
    assert study.poll()["large-r1", "task-readable"].status is Status.PASSED

    task.sql.execute("BEGIN EXCLUSIVE")
    busy = study.poll()
    assert set(busy) == {("large-r1", "task-readable")}
    assert busy["large-r1", "task-readable"].status is Status.UNVERIFIED
    task.sql.execute("ROLLBACK")

    task.sql.execute("PRAGMA user_version=9")
    unknown = study.poll()
    assert unknown["large-r1", "task-readable"].status is Status.ERROR
    assert "layout 9" in unknown["large-r1", "task-readable"].detail
    assert unknown["large-r1", "cases-ended"].status is Status.UNVERIFIED

    task.sql.close()
    task.path.unlink()
    task.folder.rmdir()
    assert "now gone" in study.poll()["large-r1", "task-readable"].detail
    assert Status.PASSED not in {
        Status(f["status"]) for (subject, _), f in study.current().items() if subject != "study"
    }


def test_a_file_that_is_not_a_task_is_an_error(study):
    (study.root / "large-1").mkdir()
    (study.root / "large-1" / "state.sqlite").write_text("not a database" * 100)
    assert study.poll()["large-r1", "task-readable"].status is Status.ERROR


def test_a_write_cut_short_is_reported_and_left_for_labllm_to_repair(study):
    task = study.task()
    task.complete()
    task.sql.close()
    script = """
        import os, sqlite3, sys
        sql = sqlite3.connect(sys.argv[1], isolation_level=None)
        sql.execute("PRAGMA cache_size=1")
        sql.execute("BEGIN")
        for i in range(300):
            sql.execute("INSERT INTO outcomes (kind, key, pass_id, ending, answer) "
                        "VALUES ('read', ?, 1, 'settled', ?)", (f"k{i}", "x" * 2000))
        os._exit(0)
    """
    subprocess.run([sys.executable, "-c", textwrap.dedent(script), str(task.path)], check=True)
    journal = task.folder / "state.sqlite-journal"
    before = task.path.read_bytes(), journal.read_bytes()
    finding = study.poll()["large-r1", "task-readable"]
    assert finding.status is Status.ERROR and "middle of a write" in finding.detail
    assert (task.path.read_bytes(), journal.read_bytes()) == before


def _comparison(cases=CASES):
    def arm(name, value):
        rows = {case: {"values": {"miss": value}} for case in cases}
        return {"id": name, "label": name, "cases": rows}

    return {
        "reference": "large",
        "cases": cases,
        "measures": [{"id": "miss", "label": "miss"}],
        "margin": 0.05,
        "arms": [arm("large", 0.1), arm("small", 0.11)],
    }


def test_the_comparison_is_reported_once_after_every_task_finished(study):
    study.plan["arms"]["small"] = study.arm("small")
    study.plan["comparison"] = "compare.json"
    source = study.root / "compare.json"
    key = ("study", "comparison-report")
    study.task().complete()
    small = study.task("small-1")
    source.write_text(json.dumps(_comparison()))
    assert study.poll()[key].status is Status.PENDING
    assert not (study.root / "out" / "comparison").exists()

    small.complete(writer="x/small")
    source.write_text(json.dumps(_comparison())[:50])
    assert "not complete JSON" in study.poll()[key].detail

    wrong = _comparison()
    wrong["arms"][1]["reported"] = {"measures": {"miss": {"excess": 0.5}}}
    source.write_text(json.dumps(wrong))
    refused = study.poll()[key]
    assert refused.status is Status.FAILED and "source disagrees" in refused.detail

    source.write_text(json.dumps(_comparison()))
    assert study.poll()[key].status is Status.PASSED
    report = study.root / "out" / "comparison" / "comparison.json"
    made = report.stat().st_mtime_ns
    ModelComparison.model_validate_json(report.read_bytes())
    assert study.poll() == {}
    assert report.stat().st_mtime_ns == made

    source.write_text(json.dumps(_comparison(["a", "b"])))
    assert study.poll()[key].status is Status.REQUIRES_REVIEW


def test_a_comparison_that_lacks_planned_cases_needs_review(study):
    study.plan["arms"]["small"] = study.arm("small")
    study.plan["comparison"] = "compare.json"
    study.task().complete()
    study.task("small-1").complete(writer="x/small")
    (study.root / "compare.json").write_text(json.dumps(_comparison(["a", "b"])))
    finding = study.poll()["study", "comparison-report"]
    assert finding.status is Status.REQUIRES_REVIEW
    assert "lacks these planned cases: c" in finding.detail


WRITER = """
    import json, os, socket, sqlite3, sys, time
    folder, count = sys.argv[1], int(sys.argv[2])
    holder = os.path.join(folder, "state.holder")
    with open(holder, "w") as f:
        json.dump({"pid": os.getpid(), "host": socket.gethostname()}, f)
    # A short wait, so that a reader that holds the file makes this process fail.
    sql = sqlite3.connect(os.path.join(folder, "state.sqlite"), timeout=2)
    for i in range(count):
        with sql:
            sql.execute("INSERT INTO outcomes (kind, key, pass_id, ending, answer, spent_usd) "
                        "VALUES ('read', ?, 1, 'settled', ?, 0.001)", (f"case-{i}", "x" * 20000))
            sql.execute("INSERT INTO checks VALUES ('read', ?, 1, 0, 'agrees', NULL)",
                        (f"case-{i}",))
        time.sleep(0.005)
    with sql:
        sql.execute("UPDATE passes SET spent_usd=0.2 WHERE pass_id=1")
    os.unlink(holder)
"""


def test_a_live_writer_is_not_disturbed(study):
    count = 150
    study.plan["cases"] = [f"case-{i}" for i in range(count)]
    script = textwrap.dedent(WRITER)

    def write(task):
        task.start()
        task.sql.close()
        return subprocess.Popen([sys.executable, "-c", script, str(task.folder), str(count)])

    def dump(task):
        with sqlite3.connect(task.path) as sql:
            return list(sql.iterdump())

    alone = study.task("alone")
    assert write(alone).wait(timeout=60) == 0

    watched = study.task()
    watcher, partial = study.watcher(), 0
    process = write(watched)
    deadline = time.monotonic() + 60
    while process.poll() is None and time.monotonic() < deadline:
        watcher.poll()
        snapshot = json.loads((study.root / "out/snapshots/large-r1.json").read_text())
        rows = (snapshot["reading"]["data"] or {}).get("outcome_rows", 0)
        partial += 0 < rows < count
    assert process.wait(timeout=1) == 0
    watcher.poll()
    watcher.close()
    assert partial > 1, "the watcher never read the task while it was being written"
    assert watcher.finished
    assert dump(watched) == dump(alone)


def test_the_command_reads_once_and_reports_a_bad_plan(study):
    study.task().complete()
    study.watcher().close()
    plan, out = study.root / "plan.json", study.root / "out"
    result = CliRunner().invoke(app, ["watch-tasks", str(plan), "--out", str(out), "--once"])
    assert result.exit_code == 0, result.output
    assert "harness  large-r1  cases-ended: passed." in result.output
    # A finished study also ends the continuous watch.
    again = CliRunner().invoke(app, ["watch-tasks", str(plan), "--out", str(out)])
    assert again.exit_code == 0 and "cases-ended" not in again.output

    plan.write_text(json.dumps({**study.plan, "cases": []}))
    bad = CliRunner().invoke(app, ["watch-tasks", str(plan), "--out", str(out)])
    assert bad.exit_code == 1 and "cases" in bad.output


def test_the_audit_opens_in_the_review_dashboard(study):
    study.task().complete()
    study.poll()
    page = study.root / "review.html"
    result = CliRunner().invoke(
        app,
        ["run", "review", str(page), "--follow-up", str(study.root / "out" / "audit.json")],
    )
    assert result.exit_code == 0, result.output
    assert '"follow_ups": [{' in page.read_text()
