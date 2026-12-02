"""File-change events (SSE) and snapshot history."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from kestrel.api.events import EventBus, WorkspaceWatcher
from kestrel.api.files import sha256_bytes
from kestrel.api.history import HistoryStore
from kestrel.api.workspace import Workspace

from .conftest import ACTOR


@pytest.fixture
def watcher(workspace_dir: Path) -> WorkspaceWatcher:
    ws = Workspace(workspace_dir)
    w = WorkspaceWatcher(ws, EventBus(), HistoryStore(workspace_dir))
    w.scan_once()  # prime
    return w


def test_external_edit_emits_file_changed_and_snapshot(
    watcher: WorkspaceWatcher, workspace_dir: Path
) -> None:
    p = workspace_dir / "suites/bench/agents/toy-science-agent.yaml"
    assert watcher.scan_once() == []  # nothing changed
    p.write_text(p.read_text() + "# agent edit\n")
    evs = watcher.scan_once()
    assert evs == [
        {
            "type": "file_changed",
            "path": "suites/bench/agents/toy-science-agent.yaml",
            "sha256": sha256_bytes(p.read_bytes()),
            "by": "external",
        }
    ]
    snaps = watcher.history.entries("suites/bench/agents/toy-science-agent.yaml")
    assert snaps[-1].sha256 == evs[0]["sha256"] and snaps[-1].by == "external"
    assert watcher.scan_once() == []  # idempotent


def test_api_writes_are_attributed_to_api(watcher: WorkspaceWatcher, workspace_dir: Path) -> None:
    p = workspace_dir / "suites/bench/suite.yaml"
    p.write_text(p.read_text() + "\n# by api\n")
    watcher.mark_api_write(p)
    assert watcher.scan_once()[0]["by"] == "api"
    p.write_text(p.read_text() + "# again, but an editor\n")
    assert watcher.scan_once()[0]["by"] == "external"


def test_new_deleted_and_touched_files(watcher: WorkspaceWatcher, workspace_dir: Path) -> None:
    new = workspace_dir / "profiles" / "p.yaml"
    new.write_text("name: x\n")
    assert [(e["path"], e["by"]) for e in watcher.scan_once()] == [("profiles/p.yaml", "external")]
    new.write_text("name: x\n")  # same content (touch)
    assert watcher.scan_once() == []
    new.unlink()
    (ev,) = watcher.scan_once()
    assert ev["path"] == "profiles/p.yaml" and ev["sha256"] is None


def test_hidden_and_non_tracked_files_ignored(
    watcher: WorkspaceWatcher, workspace_dir: Path
) -> None:
    (workspace_dir / ".kestrel" / "x.yaml").write_text("a: 1")
    (workspace_dir / "suites" / "bench" / "blob.bin").write_bytes(b"\x00")
    assert watcher.scan_once() == []


def test_job_status_events(watcher: WorkspaceWatcher, workspace_dir: Path) -> None:
    d = workspace_dir / "results" / "r1"
    d.mkdir()
    (d / "status.json").write_text(json.dumps({"state": "queued"}))
    assert watcher.scan_once() == [{"type": "job_status", "run_id": "r1", "state": "queued"}]
    (d / "status.json").write_text(json.dumps({"state": "running", "pid": 1}))
    assert watcher.scan_once() == [{"type": "job_status", "run_id": "r1", "state": "running"}]
    (d / "status.json").write_text("{torn")  # a half-written file never crashes or lies
    assert watcher.scan_once() == []


def test_history_store_content_addressed(workspace_dir: Path) -> None:
    h = HistoryStore(workspace_dir)
    a = h.record("suites/bench/suite.yaml", b"one", "x")
    assert a and h.record("suites/bench/suite.yaml", b"one", "x") == a  # dedupe
    b = h.record("suites/bench/suite.yaml", b"two", ACTOR, label="approved")
    assert h.read(a.sha256) == b"one" and h.baseline("suites/bench/suite.yaml", "approved") == b
    assert h.previous("suites/bench/suite.yaml", b.sha256) == a
    assert h.read("sha256:" + "0" * 64) is None and h.read("../../etc/passwd") is None
    with pytest.raises(ValueError):
        h.record("p", b"x", "y", label="bogus")
    # a torn index line must not break history
    with h.index.open("a") as fh:
        fh.write("{not json\n")
    assert len(h.entries("suites/bench/suite.yaml")) == 2


# ---------------------------------------------------------------- SSE endpoint

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from kestrel.api.app import Settings, create_app  # noqa: E402


def _events(text: str) -> list[dict]:
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ")]


def test_sse_streams_heartbeat_then_external_edit(workspace_dir: Path) -> None:
    app = create_app(Settings(workspace=workspace_dir, watch_poll_s=0.05, heartbeat_s=0.2))
    p = workspace_dir / "suites/bench/agents/toy-science-agent.yaml"

    def edit_later() -> None:
        time.sleep(0.4)
        p.write_text(p.read_text() + "# edited by an agent\n")

    with TestClient(app, base_url="http://127.0.0.1") as c:  # lifespan starts the watcher
        t = threading.Thread(target=edit_later)
        t.start()
        r = c.get("/api/events", params={"limit": 6, "max_seconds": 5})
        t.join()
    assert r.headers["content-type"].startswith("text/event-stream")
    evs = _events(r.text)
    assert evs[0]["type"] == "heartbeat"
    changed = [e for e in evs if e["type"] == "file_changed"]
    assert changed and changed[0]["by"] == "external"
    assert changed[0]["path"] == "suites/bench/agents/toy-science-agent.yaml"
    assert changed[0]["sha256"] == sha256_bytes(p.read_bytes())


def test_sse_api_write_is_by_api(workspace_dir: Path, variants_rel: str) -> None:
    app = create_app(
        Settings(
            workspace=workspace_dir,
            allow_writes=True,
            actor=ACTOR,
            csrf_token="x" * 40,
            watch_poll_s=0.05,
            heartbeat_s=0.2,
        )
    )
    with TestClient(app, base_url="http://127.0.0.1", headers={"X-Kestrel-Token": "x" * 40}) as c:
        v = c.get("/api/workspace/variants", params={"path": variants_rel}).json()

        def write_later() -> None:
            time.sleep(0.3)
            c.post(
                "/api/workspace/variants/reject",
                json={
                    "path": variants_rel,
                    "expected_sha256": v["sha256"],
                    "ids": [v["variant_set"]["variants"][0]["id"]],
                },
            )

        t = threading.Thread(target=write_later)
        t.start()
        r = c.get("/api/events", params={"limit": 8, "max_seconds": 5})
        t.join()
    changed = [e for e in _events(r.text) if e["type"] == "file_changed"]
    assert changed and all(e["by"] == "api" for e in changed)
    assert variants_rel in {e["path"] for e in changed}


def test_sse_without_workspace_still_heartbeats(runs_dir: Path) -> None:
    c = TestClient(create_app(Settings(runs_dir=runs_dir)), base_url="http://127.0.0.1")
    r = c.get("/api/events", params={"limit": 1})
    assert _events(r.text)[0]["type"] == "heartbeat"
