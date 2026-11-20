import json
from pathlib import Path

from fastapi.testclient import TestClient

from kestrel.api.app import Settings, create_app
from kestrel.integrations.kosmos_archive import migrate_legacy, new_run_dir, publish_run


def test_live_and_migrated_posthoc_share_catalog(tmp_path: Path):
    runs = tmp_path / "runs"
    legacy = tmp_path / "old"
    ids = {"persona_id": "persona", "project_id": "project", "session_id": "session"}
    manifest = '{"persona_id":"persona","project_id":"project","session_id":"session"}'
    live = new_run_dir(runs, **ids) / "provider"
    live.mkdir(parents=True)
    (live / "manifest.json").write_text(manifest)
    assert publish_run(runs, live, mode="live") == live
    trajectories = live / "trajectories"
    trajectories.mkdir()
    (trajectories / "child.json").write_text('{"project_id":"project"}')
    history = trajectories / "child.history.json"
    first_state = {"nested": [1, {"text": 'a " quote, \\ and ]'}]}
    history.write_text(
        json.dumps(
            {
                "other": {"agent_state": ["wrong"]},
                "agent_state": [first_state, {"text": "x" * 100_000}, None],
            }
        )
    )
    (trajectories / "alias.history.json").symlink_to(history)

    source = legacy / "reattach"
    source.mkdir(parents=True)
    (source / "manifest.json").write_text(manifest)
    (source / "monitor.json").write_text("{}")
    body = b'{"messages":[{"role":"assistant","content":"observed"}]}'
    (source / "conversation.json").write_bytes(body)
    assert len(migrate_legacy(runs, legacy)) == 1 and source.is_dir()
    target = Path(migrate_legacy(runs, legacy, apply=True)[0]["destination"])
    assert not source.exists() and (target / "conversation.json").read_bytes() == body
    assert migrate_legacy(runs, legacy, apply=True) == []

    with TestClient(create_app(Settings(runs_dir=runs)), base_url="http://localhost") as client:
        catalog = client.get("/api/run-catalog").json()["runs"]
        assert len(catalog) == 2 and {r["kind"] for r in catalog} == {"provider run"}
        reviews = [client.get(f"/api/runs/{r['run_id']}/review").json() for r in catalog]
        assert {r["provenance"]["collection mode"] for r in reviews} == {"live", "posthoc"}
        assert all(any(n["kind"] == "session" for n in r["nodes"]) for r in reviews)
        assert not any(n["kind"] == "task" for r in reviews for n in r["nodes"])
        review = next(r for r in reviews if r["provenance"]["collection mode"] == "live")
        assert any(n.get("history_trajectory_id") == "child" for n in review["nodes"])
        url = f"/api/runs/{review['run_id']}/trajectory-history"
        page = client.get(f"{url}/child?limit=1").json()
        assert page["next_offset"] == 1
        assert json.loads(page["states"][0]["preview"]) == first_state
        page = client.get(f"{url}/child?offset=1&limit=2").json()
        assert page["next_offset"] is None
        assert [s["index"] for s in page["states"]] == [1, 2]
        assert page["states"][0]["truncated"] and len(page["states"][0]["preview"]) == 4000
        assert client.get(f"{url}/alias").status_code == 404
        assert client.get(f"{url}/child?limit=26").status_code == 422
