"""RunStore and path handling (no web framework needed)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kestrel.api.paths import UnsafePath, check_id, resolve_inside
from kestrel.api.store import NotFound, RunStore, SchemaDrift
from tests.api.conftest import write_run


@pytest.mark.parametrize("value", ["ui-demo", "run_1", "a.b", "20260101T000000Z-abcd1234"])
def test_check_id_accepts(value: str) -> None:
    assert check_id(value, "x") == value


@pytest.mark.parametrize(
    "value", ["", ".", "..", "../x", "a/b", "a\\b", ".hidden", "a..b", "x\x00", "a b", "%2e%2e"]
)
def test_check_id_rejects(value: str) -> None:
    with pytest.raises(UnsafePath):
        check_id(value, "x")


def test_resolve_inside_blocks_escape(tmp_path: Path) -> None:
    with pytest.raises(UnsafePath):
        resolve_inside(tmp_path, "..", "etc")
    assert resolve_inside(tmp_path, "a", "b") == (tmp_path / "a" / "b").resolve()


def test_list_runs_reports_broken_runs(runs_dir: Path) -> None:
    write_run(runs_dir, "old-schema", schema_version="kestrel.bench_run/v1")
    (runs_dir / "incomplete").mkdir()
    (runs_dir / "bad-json").mkdir()
    (runs_dir / "bad-json" / "run.json").write_text("{not json")
    (runs_dir / ".hidden").mkdir()
    runs = {r.run_id: r for r in RunStore(runs_dir).list_runs()}
    assert set(runs) == {"run-a", "old-schema", "incomplete", "bad-json"}
    assert runs["run-a"].error is None
    assert runs["run-a"].provenance == "synthetic_fixture"
    assert (runs["run-a"].n_dev_cases, runs["run-a"].n_heldout_cases) == (1, 0)
    assert runs["run-a"].has_aggregation is False
    assert "unsupported run schema" in (runs["old-schema"].error or "")
    assert runs["incomplete"].error and runs["bad-json"].error


def test_list_runs_missing_dir(tmp_path: Path) -> None:
    assert RunStore(tmp_path / "nope").list_runs() == []


def test_run_drift_is_reported(runs_dir: Path) -> None:
    run = json.loads((runs_dir / "run-a" / "run.json").read_text())
    run["metrics"]["case-a"]["des-a"][0]["status"] = "skipped"  # unknown status
    (runs_dir / "run-a" / "run.json").write_text(json.dumps(run))
    with pytest.raises(SchemaDrift) as exc:
        RunStore(runs_dir).run("run-a")
    assert exc.value.file == "run-a/run.json"
    assert any("status" in e for e in exc.value.errors)


def test_artifact_and_report(runs_dir: Path) -> None:
    store = RunStore(runs_dir)
    art = store.artifact("run-a", "case-a", "des-a")
    assert art.data["schema_version"] == "kestrel.evaluation_artifact/v2"
    assert art.semantic_errors == []
    assert store.report("run-a").data.startswith("# Run run-a")


@pytest.mark.parametrize(
    "args",
    [
        ("..", "case-a", "des-a"),
        ("run-a", "..", "des-a"),
        ("run-a", "case-a", "../../run.json"),
        ("run-a", "case-a", "missing"),
        ("nope", "case-a", "des-a"),
    ],
)
def test_artifact_not_found(runs_dir: Path, args: tuple[str, str, str]) -> None:
    with pytest.raises(NotFound):
        RunStore(runs_dir).artifact(*args)


def test_symlink_escape_is_not_served(runs_dir: Path) -> None:
    link = runs_dir / "run-a" / "artifacts" / "case-a" / "leak.json"
    link.symlink_to(runs_dir.parent / "secret.json")
    with pytest.raises(NotFound):
        RunStore(runs_dir).artifact("run-a", "case-a", "leak")
    (runs_dir / "linked-run").symlink_to(runs_dir / "run-a")
    assert "linked-run" not in {r.run_id for r in RunStore(runs_dir).list_runs()}


def test_invalid_artifact_is_drift(runs_dir: Path) -> None:
    p = runs_dir / "run-a" / "artifacts" / "case-a" / "des-a.json"
    p.write_text(json.dumps({"schema_version": "kestrel.evaluation_artifact/v9", "case_id": "x"}))
    with pytest.raises(SchemaDrift) as exc:
        RunStore(runs_dir).artifact("run-a", "case-a", "des-a")
    assert exc.value.schema_version == "kestrel.evaluation_artifact/v9"


def test_run_is_served_as_v3(runs_dir: Path) -> None:
    run = RunStore(runs_dir).run("run-a").data
    assert run["schema_version"] == "kestrel.bench_run/v3"
    assert run["caveats"] == [{"id": "fixture", "text": "fixture caveat"}]
    assert run["migrated_from"] is None


def test_v2_run_is_migrated_on_read(runs_dir: Path) -> None:
    from tests.api.conftest import make_v2_run_dict

    d = runs_dir / "run-v2"
    d.mkdir()
    (d / "run.json").write_text(json.dumps(make_v2_run_dict()))
    store = RunStore(runs_dir)
    assert {r.run_id: r.error for r in store.list_runs()}["run-v2"] is None
    run = store.run("run-v2").data
    assert run["schema_version"] == "kestrel.bench_run/v3"
    assert run["migrated_from"] == "kestrel.bench_run/v2"
    assert run["environment"]["git_commit"] is None  # literal "HEAD" is not a commit
    assert run["inputs"] is None
    assert run["caveats"][0]["id"] == "integrity-structural"


def test_agent_runs(runs_dir: Path) -> None:
    loaded = RunStore(runs_dir).agent_runs("run-a", "case-a", "des-a")
    assert loaded.path == "run-a/agent_runs/case-a/des-a/manifest.json"
    assert loaded.data["manifest"]["variants"] == {"drop:x": "variant__drop_x.json"}
    assert loaded.data["reference"]["agent_name"] == "ref"
    assert loaded.data["variants"]["drop:x"]["agent_name"] == "var"


@pytest.mark.parametrize(
    "args",
    [
        ("..", "case-a", "des-a"),
        ("run-a", "..", "des-a"),
        ("run-a", "case-a", ".."),
        ("run-a", "case-a", "missing"),
        ("nope", "case-a", "des-a"),
    ],
)
def test_agent_runs_not_found(runs_dir: Path, args: tuple[str, str, str]) -> None:
    with pytest.raises(NotFound):
        RunStore(runs_dir).agent_runs(*args)


def _manifest(runs_dir: Path) -> Path:
    return runs_dir / "run-a" / "agent_runs" / "case-a" / "des-a" / "manifest.json"


@pytest.mark.parametrize(
    "name", ["../../../../secret.json", "../des-a/reference.json", "/etc/passwd", "missing.json"]
)
def test_agent_runs_manifest_cannot_escape(runs_dir: Path, name: str) -> None:
    mp = _manifest(runs_dir)
    m = json.loads(mp.read_text())
    m["variants"]["drop:x"] = name
    mp.write_text(json.dumps(m))
    with pytest.raises(SchemaDrift) as exc:
        RunStore(runs_dir).agent_runs("run-a", "case-a", "des-a")
    assert "do-not-serve" not in str(exc.value.errors)


def test_agent_runs_manifest_drift(runs_dir: Path) -> None:
    mp = _manifest(runs_dir)
    mp.write_text(json.dumps({"schema_version": "kestrel.agent_runs_manifest/v9"}))
    with pytest.raises(SchemaDrift) as exc:
        RunStore(runs_dir).agent_runs("run-a", "case-a", "des-a")
    assert exc.value.schema_version == "kestrel.agent_runs_manifest/v9"


def test_agent_runs_manifest_must_match_path(runs_dir: Path) -> None:
    mp = _manifest(runs_dir)
    m = json.loads(mp.read_text())
    m["designer"] = "someone-else"
    mp.write_text(json.dumps(m))
    with pytest.raises(SchemaDrift):
        RunStore(runs_dir).agent_runs("run-a", "case-a", "des-a")


def test_agent_run_file_drift(runs_dir: Path) -> None:
    p = _manifest(runs_dir).parent / "reference.json"
    p.write_text(json.dumps({"agent_name": "x"}))
    with pytest.raises(SchemaDrift) as exc:
        RunStore(runs_dir).agent_runs("run-a", "case-a", "des-a")
    assert exc.value.file.endswith("reference.json")


def test_store_has_no_web_dependency() -> None:
    import subprocess
    import sys

    code = (
        "import sys, kestrel.api.store, kestrel.models.run; "
        "assert not {'fastapi', 'uvicorn', 'starlette'} & set(sys.modules)"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
