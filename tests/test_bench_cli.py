import json

import pytest
from typer.testing import CliRunner

from kestrel.bench import run_bench
from kestrel.cli import app
from tests.conftest import FIXTURES, SUITE_DIR

runner = CliRunner()


def _strip_volatile(run: dict) -> dict:
    run = json.loads(json.dumps(run))
    for k in ("run_id", "created", "environment"):
        run.pop(k)
    for per_b in run["metrics"].values():
        for ms in per_b.values():
            for m in ms:
                if m["metric_id"] in {
                    "eff.generation_wall_time_s",
                    "aut.wall_time_s",
                }:
                    m["value"] = None
    for o in run["outcomes"]:
        o["wall_time_seconds"] = None
    return run


def test_end_to_end_run_writes_structured_results_and_report(tmp_path):
    run_dir = run_bench(SUITE_DIR, runs_dir=tmp_path, run_id="r1", imports_dir=FIXTURES)
    run = json.loads((run_dir / "run.json").read_text())
    assert run["schema_version"] == "kestrel.bench_run/v3"
    assert run["suite"]["provenance"] == "synthetic_fixture"
    statuses = {(o["case_id"], o["designer"]): o["status"] for o in run["outcomes"]}
    assert statuses[("dev-lit-evidence", "kestrel-composer-v0")] == "supported"
    assert statuses[("dev-lit-evidence", "benchmark-agent")] == "supported"  # via import
    assert statuses[("dev-coding-reproducible", "benchmark-agent")] == "unsupported"
    assert statuses[("dev-lit-evidence", "autoscibench")] == "unsupported"
    assert all(s != "failed" for s in statuses.values())
    # Artifacts persisted and re-validated
    for o in run["outcomes"]:
        if o["artifact_path"]:
            assert (run_dir / o["artifact_path"]).exists()
    assert (
        run_dir / "agent_runs" / "dev-lit-evidence" / "kestrel-composer-v0" / "reference.json"
    ).exists()
    report = (run_dir / "report.md").read_text()
    assert "Synthetic fixture suite" in report and "## Caveats" in report
    # Benchmark-Agent import has UNKNOWN graders -> nothing graded -> no detection claims
    dets = run["detections"]["dev-lit-evidence"]["benchmark-agent"]
    assert all(d["detected"] is None for d in dets)


def test_runs_are_reproducible(tmp_path):
    a = run_bench(SUITE_DIR, runs_dir=tmp_path, run_id="a", designers=["kestrel-composer-v0"])
    b = run_bench(SUITE_DIR, runs_dir=tmp_path, run_id="b", designers=["kestrel-composer-v0"])
    ra, rb = (json.loads((d / "run.json").read_text()) for d in (a, b))
    assert _strip_volatile(ra) == _strip_volatile(rb)
    art_a = (a / "artifacts" / "dev-lit-evidence" / "kestrel-composer-v0.json").read_text()
    art_b = (b / "artifacts" / "dev-lit-evidence" / "kestrel-composer-v0.json").read_text()
    strip = lambda s: {k: v for k, v in json.loads(s).items() if k != "generation"}  # noqa: E731
    assert strip(art_a) == strip(art_b)


def test_cli_workflow(tmp_path, monkeypatch):
    r = runner.invoke(
        app,
        [
            "bench",
            "run",
            "--suite",
            str(SUITE_DIR),
            "--runs-dir",
            str(tmp_path),
            "--run-id",
            "cli",
            "--split",
            "dev",
            "--designer",
            "kestrel-composer-v0",
            "--designer",
            "deterministic-template",
        ],
    )
    assert r.exit_code == 0, r.output
    assert "run_id: cli" in r.output
    r = runner.invoke(
        app, ["bench", "report", "--run", "cli", "--runs-dir", str(tmp_path), "--print"]
    )
    assert r.exit_code == 0 and "Evaluation design run" in r.output
    art = tmp_path / "cli" / "artifacts" / "dev-lit-evidence" / "kestrel-composer-v0.json"
    r = runner.invoke(app, ["inspect", str(art)])
    assert r.exit_code == 0 and "schema: valid" in r.output
    r = runner.invoke(app, ["inspect", str(SUITE_DIR / "cases" / "dev-lit-evidence.yaml")])
    assert r.exit_code == 0 and "design request dev-lit-evidence" in r.output
    r = runner.invoke(app, ["inspect", str(tmp_path / "cli")])
    assert r.exit_code == 0 and "run cli" in r.output
    monkeypatch.chdir(tmp_path)
    r = runner.invoke(app, ["run-agent", "--artifact", str(art), "--mutation", "trust_citations"])
    assert r.exit_code == 0 and "toy-science-agent+trust_citations" in r.output


@pytest.mark.parametrize("split", ["dev", "heldout", "all"])
def test_bench_variant_execution_and_approval_snapshots_follow_scope(tmp_path, split):
    run_dir = run_bench(
        SUITE_DIR, runs_dir=tmp_path, split=split, designers=["deterministic-template"]
    )
    run = json.loads((run_dir / "run.json").read_text())
    expected_splits = {"dev", "heldout"} if split == "all" else {split}
    assert {v["split"] for v in run["suite"]["variants"]} == expected_splits
    detected_ids = {
        d["variant_id"]
        for case in run["detections"].values()
        for detections in case.values()
        for d in detections
    }
    assert detected_ids == {v["id"] for v in run["suite"]["variants"]}
    has_snapshot = split in ("all", "dev")
    assert (run["suite"]["variant_set"] is not None) == has_snapshot
    assert (run["inputs"]["variant_set"] is not None) == has_snapshot
    assert (run["inputs"]["variant_log"] is not None) == has_snapshot
    assert (run_dir / "inputs" / "variants").exists() == has_snapshot
    if split == "dev":
        assert run["inputs"]["variant_set"]["source"].startswith("<dev projection")
        assert run["inputs"]["variant_log"]["source"].startswith("<dev projection")


def test_cli_inspect_rejects_invalid_artifact(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"schema_version": "kestrel.evaluation_artifact/v1", "case_id": "x"}))
    r = runner.invoke(app, ["inspect", str(bad)])
    assert r.exit_code == 1 and "INVALID" in r.output


def test_cli_designers_list_and_prepare(tmp_path):
    r = runner.invoke(app, ["designers", "list"])
    assert r.exit_code == 0 and "autoscibench" in r.output and "not generally available" in r.output
    r = runner.invoke(
        app,
        [
            "designers",
            "prepare",
            "benchmark-agent",
            "--suite",
            str(SUITE_DIR),
            "--out",
            str(tmp_path / "q"),
        ],
    )
    assert r.exit_code == 0
    assert len(list((tmp_path / "q").glob("*.json"))) == 6


def test_cli_aggregation_is_opt_in(tmp_path):
    pol = tmp_path / "agg.yaml"
    pol.write_text(
        "name: demo\n"
        "weights: {integrity.provenance_complete: 1, integrity.near_duplicate_rate: 1}\n"
        "invert: [integrity.near_duplicate_rate]\n"
    )
    r = runner.invoke(
        app,
        [
            "bench",
            "run",
            "--suite",
            str(SUITE_DIR),
            "--runs-dir",
            str(tmp_path),
            "--run-id",
            "agg",
            "--designer",
            "kestrel-composer-v0",
            "--aggregation",
            str(pol),
        ],
    )
    assert r.exit_code == 0, r.output
    run = json.loads((tmp_path / "agg" / "run.json").read_text())
    assert run["aggregates"]["dev-lit-evidence"]["kestrel-composer-v0"]["value"] == 1.0
    plain = runner.invoke(
        app,
        [
            "bench",
            "run",
            "--suite",
            str(SUITE_DIR),
            "--runs-dir",
            str(tmp_path),
            "--run-id",
            "plain",
            "--designer",
            "kestrel-composer-v0",
        ],
    )
    assert plain.exit_code == 0
    assert json.loads((tmp_path / "plain" / "run.json").read_text())["aggregates"] == {}


def test_quickstart_example_runs(capsys, monkeypatch, tmp_path):
    import runpy
    import sys

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["custom_agent_quickstart", "--suite", str(SUITE_DIR)])
    runpy.run_module("kestrel.examples.custom_agent_quickstart", run_name="__main__")
    out = capsys.readouterr().out
    assert "Variant 'assume_consensus'" in out and "outcome=detected" in out
    assert "outcome=no_false_alarm" in out


def test_v1_run_json_still_renders(tmp_path):
    import shutil

    d = tmp_path / "old"
    d.mkdir()
    shutil.copy(FIXTURES / "legacy" / "bench_run_v1.json", d / "run.json")
    r = runner.invoke(app, ["bench", "report", "--run", str(d), "--print"])
    assert r.exit_code == 0, r.output
    assert "Designer availability" in r.output and "noop_control" in r.output
    r = runner.invoke(app, ["inspect", str(d)])
    assert r.exit_code == 0 and "kestrel-composer-v0" in r.output


def test_cli_deprecated_baseline_flag_and_variants_commands(tmp_path):
    r = runner.invoke(
        app,
        [
            "bench",
            "run",
            "--suite",
            str(SUITE_DIR),
            "--runs-dir",
            str(tmp_path),
            "--run-id",
            "d",
            "--case",
            "dev-lit-evidence",
            "--baseline",
            "kestrel-composer-v0",
            "--no-variants",
        ],
    )
    assert r.exit_code == 0, r.output
    run = json.loads((tmp_path / "d" / "run.json").read_text())
    assert run["config"]["designers"] == ["kestrel-composer-v0"] and run["detections"] == {}
    vf = tmp_path / "v.yaml"
    r = runner.invoke(app, ["variants", "propose", "--suite", str(SUITE_DIR), "--out", str(vf)])
    assert r.exit_code == 0 and vf.exists(), r.output
    r = runner.invoke(app, ["variants", "propose", "--suite", str(SUITE_DIR), "--out", str(vf)])
    assert r.exit_code != 0  # never overwrite approval edits silently
    r = runner.invoke(
        app, ["variants", "approve", str(vf), "--by", "expert:test", "--id", "noop_control"]
    )
    assert r.exit_code == 0 and "1 intervention" in r.output
    r = runner.invoke(app, ["inspect", str(vf)])
    assert r.exit_code == 0 and "approved" in r.output
    for kind in ("artifact", "request", "variant-set", "profile", "prereg"):
        assert runner.invoke(app, ["schema", kind]).exit_code == 0
