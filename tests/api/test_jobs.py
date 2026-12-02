"""Run launcher + jobs: pre-flight, background subprocess, status.json, log tail, cancel.
Offline only; most tests use a tiny fake command, one runs the real offline bench."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

from kestrel.api.jobs import (
    JobConflict,
    JobError,
    JobManager,
    JobNotFound,
    scrubbed_env,
)
from kestrel.api.workspace import Workspace


def fake(script: str):
    """Command factory running ``python -c script`` in place of ``kestrel bench run``."""

    def make(suite_dir, run_id, designers, split, prereg):
        return [sys.executable, "-c", script, str(suite_dir.parent.parent / "results" / run_id)]

    return make


OK = (
    "import sys, pathlib, json; d = pathlib.Path(sys.argv[1]); print('working'); "
    "(d / 'run.json').write_text('{}')"
)
FAIL = "import sys; print('boom'); sys.exit(3)"
SLEEP = "import time; print('started', flush=True); time.sleep(60)"


def wait_state(m: JobManager, run_id: str, want: set[str], timeout: float = 15.0) -> str:
    end = time.time() + timeout
    while time.time() < end:
        s = m.status(run_id).state
        if s in want:
            return s
        time.sleep(0.05)
    raise AssertionError(f"job stuck in {m.status(run_id).state}")


@pytest.fixture
def mgr(workspace_dir: Path) -> JobManager:
    return JobManager(Workspace(workspace_dir), command_factory=fake(OK))


def test_preflight_lists_unsupported_with_reasons_and_offline_flag(mgr: JobManager) -> None:
    pre = mgr.preflight("bench")
    assert pre["provenance"] == "synthetic_fixture" and pre["n_cases"] == 6
    rows = {r["name"]: r for r in pre["designers"]}
    assert (
        rows["deterministic-template"]["launchable"] and rows["deterministic-template"]["offline"]
    )
    assert rows["autoscibench"]["available"] is False and rows["autoscibench"]["reason"]
    gl = rows["generic-llm"]
    # not launchable offline unless it has no network/paid requirement; reason is always shown
    assert gl["launchable"] == (not gl["requires_network"] and not gl["requires_paid_api"])
    assert "Offline runs only" in pre["paid_note"]
    assert pre["preregistrations"] == []


def test_preflight_unknown_designer_and_suite(mgr: JobManager) -> None:
    rows = mgr.preflight("bench", ["nope"])["designers"]
    assert rows[0]["known"] is False and rows[0]["launchable"] is False
    with pytest.raises(JobNotFound):
        mgr.preflight("../x")
    with pytest.raises(JobNotFound):
        mgr.preflight("missing")


def test_preflight_reports_prereg_status(workspace_dir: Path, mgr: JobManager) -> None:
    (workspace_dir / "preregistrations" / "bad.yaml").write_text("nope: 1\n")
    st = {p["path"]: p for p in mgr.preflight("bench")["preregistrations"]}
    assert st["preregistrations/bad.yaml"]["status"] == "invalid"


def test_launch_done_with_status_and_log(mgr: JobManager, workspace_dir: Path) -> None:
    st = mgr.launch("bench", ["deterministic-template"], run_id="r1")
    assert st.state == "running" and st.pid and st.log == "job.log"
    assert wait_state(mgr, "r1", {"done", "failed"}) == "done"
    final = mgr.status("r1")
    assert final.exit_code == 0 and final.finished and final.error is None
    assert "working" in mgr.log_tail("r1")["text"]
    raw = json.loads((workspace_dir / "results/r1/status.json").read_text())
    assert raw["schema_version"] == "kestrel.job_status/v1" and raw["state"] == "done"
    assert "--allow-paid-api" not in raw["command"]


def test_launch_failed_has_exit_code(workspace_dir: Path) -> None:
    m = JobManager(Workspace(workspace_dir), command_factory=fake(FAIL))
    m.launch("bench", ["deterministic-template"], run_id="r2")
    assert wait_state(m, "r2", {"done", "failed"}) == "failed"
    assert m.status("r2").exit_code == 3 and "boom" in m.log_tail("r2")["text"]


def test_done_requires_run_json(workspace_dir: Path) -> None:
    m = JobManager(Workspace(workspace_dir), command_factory=fake("print('quiet success')"))
    m.launch("bench", ["deterministic-template"], run_id="r3")
    assert wait_state(m, "r3", {"done", "failed"}) == "failed"
    assert "without writing run.json" in (m.status("r3").error or "")


def test_cancel_stops_process_group(workspace_dir: Path) -> None:
    m = JobManager(Workspace(workspace_dir), command_factory=fake(SLEEP))
    st = m.launch("bench", ["deterministic-template"], run_id="r4")
    time.sleep(0.3)
    with pytest.raises(JobConflict, match="another job"):
        m.launch("bench", ["deterministic-template"], run_id="r5")
    out = m.cancel("r4")
    assert out.state == "cancelled" and out.error == "cancelled by user"
    assert st.pid is not None
    with pytest.raises(ProcessLookupError):
        for _ in range(50):
            os.kill(st.pid, 0)
            time.sleep(0.05)
    with pytest.raises(JobConflict, match="already cancelled"):
        m.cancel("r4")


def test_one_job_at_a_time_and_immutable_runs(mgr: JobManager) -> None:
    mgr.launch("bench", ["deterministic-template"], run_id="r6")
    wait_state(mgr, "r6", {"done", "failed"})
    with pytest.raises(JobConflict, match="already exists"):
        mgr.launch("bench", ["deterministic-template"], run_id="r6")


def test_refuses_paid_and_networked_designers(mgr: JobManager, workspace_dir: Path) -> None:
    class Paid:
        class info:
            requires_network = True
            requires_paid_api = True

        def availability(self, ctx):
            from kestrel.designers import Availability

            return Availability(False, "needs --allow-paid-api")

        def check_case(self, c, ctx):
            return self.availability(ctx)

    m = JobManager(Workspace(workspace_dir), registry={"paid": Paid()}, command_factory=fake(OK))
    with pytest.raises(JobError, match="needs network/paid API"):
        m.launch("bench", ["paid"], run_id="x1")
    assert not (workspace_dir / "results" / "x1").exists()  # nothing created


@pytest.mark.parametrize("bad", ["../x", "a/b", ".hidden", ""])
def test_run_id_is_validated(mgr: JobManager, bad: str) -> None:
    with pytest.raises(JobNotFound):
        mgr.launch("bench", ["deterministic-template"], run_id=bad)


def test_stale_running_status_becomes_failed(mgr: JobManager, workspace_dir: Path) -> None:
    d = workspace_dir / "results" / "ghost"
    d.mkdir()
    (d / "status.json").write_text(
        json.dumps(
            {
                "schema_version": "kestrel.job_status/v1",
                "run_id": "ghost",
                "state": "running",
                "suite": "bench",
                "designers": [],
                "split": "all",
                "pid": 2**22 + 12345,
                "created": "2026-01-01T00:00:00+00:00",
                "command": [],
            }
        )
    )
    st = mgr.status("ghost")
    assert st.state == "failed" and "process is gone" in (st.error or "")
    with pytest.raises(JobConflict):  # and no pid read from a file is ever signalled
        mgr.cancel("ghost")


def test_only_own_processes_can_be_cancelled(mgr: JobManager, workspace_dir: Path) -> None:
    d = workspace_dir / "results" / "foreign"
    d.mkdir()
    (d / "status.json").write_text(
        json.dumps(
            {
                "schema_version": "kestrel.job_status/v1",
                "run_id": "foreign",
                "state": "running",
                "suite": "bench",
                "designers": [],
                "split": "all",
                "pid": os.getpid(),
                "created": "2026-01-01T00:00:00+00:00",
                "command": [],
            }
        )
    )
    with pytest.raises(JobConflict, match="did not start"):
        mgr.cancel("foreign")


def test_env_is_scrubbed() -> None:
    env = scrubbed_env(
        {"PATH": "/bin", "OPENAI_API_KEY": "k", "HF_TOKEN": "t", "KESTREL_AGENT_SESSION": "1"}
    )
    assert env["PATH"] == "/bin" and env["HF_HUB_OFFLINE"] == "1"
    assert not {"OPENAI_API_KEY", "HF_TOKEN", "KESTREL_AGENT_SESSION"} & set(env)


def test_log_tail_is_bounded(mgr: JobManager, workspace_dir: Path) -> None:
    mgr.launch("bench", ["deterministic-template"], run_id="r7")
    wait_state(mgr, "r7", {"done", "failed"})
    (workspace_dir / "results/r7/job.log").write_text("x" * 200_000)
    t = mgr.log_tail("r7", max_bytes=10**9)
    assert len(t["text"]) <= 64 * 1024 and t["truncated"] is True and t["size"] == 200_000


def test_real_offline_bench_run(workspace_dir: Path) -> None:
    """The actual launcher command, on the synthetic fixture suite, offline."""
    m = JobManager(Workspace(workspace_dir))
    m.launch("bench", ["deterministic-template"], run_id="real", split="dev")
    assert wait_state(m, "real", {"done", "failed"}, timeout=120) == "done", m.log_tail("real")
    assert (workspace_dir / "results/real/run.json").is_file()
    from kestrel.api.store import RunStore

    assert [r.run_id for r in RunStore(workspace_dir / "results").list_runs()] == ["real"]


# ------------------------------------------------------------------ HTTP
pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from kestrel.api.app import Settings, create_app  # noqa: E402

TOKEN = "j" * 40


def test_job_routes(workspace_dir: Path) -> None:
    app = create_app(Settings(workspace=workspace_dir, allow_writes=True, csrf_token=TOKEN))
    app.state.jobs._factory = fake(OK)
    c = TestClient(app, base_url="http://127.0.0.1", headers={"X-Kestrel-Token": TOKEN})
    pre = c.get("/api/workspace/preflight", params={"suite": "bench"}).json()
    assert pre["designers"]
    assert c.get("/api/workspace/preflight", params={"suite": "../x"}).status_code == 404
    r = c.post(
        "/api/workspace/jobs",
        json={"suite": "bench", "designers": ["deterministic-template"], "run_id": "h1"},
    )
    assert r.status_code == 200 and r.json()["state"] == "running"
    wait_state(app.state.jobs, "h1", {"done", "failed"})
    assert c.get("/api/workspace/jobs/h1").json()["state"] == "done"
    assert "working" in c.get("/api/workspace/jobs/h1/log").json()["text"]
    assert [j["run_id"] for j in c.get("/api/workspace/jobs").json()["jobs"]] == ["h1"]
    dup = c.post(
        "/api/workspace/jobs",
        json={"suite": "bench", "designers": ["deterministic-template"], "run_id": "h1"},
    )
    assert dup.status_code == 409
    bad = c.post("/api/workspace/jobs", json={"suite": "bench", "designers": ["nope"]})
    assert bad.status_code == 422 and bad.json()["error"] == "validation_failed"
    assert c.get("/api/workspace/jobs/missing").status_code == 404
    # status.json is picked up by the watcher as a job_status event
    app.state.watcher.scan_once()
    # read-only server refuses launches
    ro = TestClient(
        create_app(Settings(workspace=workspace_dir, csrf_token=TOKEN)),
        base_url="http://127.0.0.1",
        headers={"X-Kestrel-Token": TOKEN},
    )
    assert (
        ro.post("/api/workspace/jobs", json={"suite": "bench", "designers": ["x"]}).status_code
        == 405
    )
