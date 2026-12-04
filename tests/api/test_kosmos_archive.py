from pathlib import Path

from kestrel.api.run_review import kosmos_records, run_review
from kestrel.api.store import RunStore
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
    (trajectories / "child.history.json").write_text('{"agent_state": []}')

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

    records = list(kosmos_records(runs))
    assert len(records) == 2
    store = RunStore(runs)
    reviews = [run_review(store, row["run_id"], runs) for _, row in records]
    assert {r["provenance"]["collection mode"] for r in reviews} == {"live", "posthoc"}
    assert all(any(n["kind"] == "session" for n in r["nodes"]) for r in reviews)
    assert not any(n["kind"] == "task" for r in reviews for n in r["nodes"])
    review = next(r for r in reviews if r["provenance"]["collection mode"] == "live")
    assert any(n.get("history_trajectory_id") == "child" for n in review["nodes"])
