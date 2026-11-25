"""run.json v3 model, input snapshots, agent-runs manifests, git commit, and the M3.5 CLI."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from typer.main import get_command
from typer.testing import CliRunner

import kestrel.bench as bench
from kestrel.bench import environment_metadata, run_bench, variant_file_names
from kestrel.cli import app
from kestrel.metrics import MetricProfile
from kestrel.models.run import (
    AgentRunsManifest,
    BenchRun,
    clean_git_commit,
    load_bench_run,
    migrate_run,
)
from kestrel.reports import render
from tests.conftest import SUITE_DIR

runner = CliRunner()


def test_serve_defaults_to_read_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import kestrel.api.__main__ as api_main

    monkeypatch.chdir(tmp_path)
    calls = []
    monkeypatch.setattr(api_main, "main", lambda argv: calls.append(api_main.parse_args(argv)) or 0)
    result = runner.invoke(app, ["serve"])
    assert result.exit_code == 0, result.output
    assert not (tmp_path / ".kestrel").exists()
    assert calls[0].workspace is None and calls[0].chat is None
    assert not calls[0].allow_writes and not calls[0].allow_chat


def test_serve_requires_explicit_live_chat_permission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kestrel.api.__main__ as api_main

    calls = []
    monkeypatch.setattr(api_main, "main", lambda argv: calls.append(api_main.parse_args(argv)) or 0)
    args = ["serve", "--workspace", str(tmp_path), "--allow-writes", "--chat", "ldp"]
    rejected = runner.invoke(app, args)
    assert rejected.exit_code == 2
    assert "add --allow-chat" in rejected.output
    allowed = runner.invoke(app, [*args, "--allow-chat"])
    assert allowed.exit_code == 0, allowed.output
    assert calls[0].workspace == tmp_path and calls[0].chat == "ldp"
    assert calls[0].allow_writes and calls[0].allow_chat


@pytest.fixture(scope="module")
def run_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    runs = tmp_path_factory.mktemp("runs")
    return run_bench(
        SUITE_DIR,
        runs_dir=runs,
        run_id="m",
        case_ids=["dev-lit-evidence"],
        designers=["kestrel-composer-v0", "deterministic-template"],
    )


# ------------------------------------------------------------------ git commit


@pytest.mark.parametrize(
    ("out", "expected"),
    [
        ("HEAD\n", None),
        ("", None),
        ("fatal: not a git repository\n", None),
        ("abc12\n", None),  # too short
        ("A" * 40 + "\n", "a" * 40),
        ("0123456789abcdef0123456789abcdef01234567\n", "0123456789abcdef0123456789abcdef01234567"),
    ],
)
def test_git_commit_only_records_shas(monkeypatch, tmp_path, out, expected):
    class Done:
        stdout = out

    monkeypatch.setattr(bench.subprocess, "run", lambda *a, **k: Done())
    assert environment_metadata(tmp_path)["git_commit"] == expected
    assert clean_git_commit(out) == expected


def test_git_commit_none_in_repo_without_commits(tmp_path):
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    assert environment_metadata(tmp_path)["git_commit"] is None


# ------------------------------------------------------------------ run.json v3


def test_run_json_validates_as_bench_run_v3(run_dir):
    raw = json.loads((run_dir / "run.json").read_text())
    run = BenchRun.model_validate(raw)
    assert run.schema_version == "kestrel.bench_run/v3"
    assert run.migrated_from is None
    ids = [c.id for c in run.caveats]
    assert ids[:2] == ["integrity-structural", "composer-v0-not-method"]
    assert "variant-outcomes" in ids
    assert "aut-usage-scope" in ids


def test_caveats_follow_designers(tmp_path):
    d = run_bench(
        SUITE_DIR,
        runs_dir=tmp_path,
        run_id="t",
        case_ids=["dev-lit-evidence"],
        designers=["deterministic-template"],
        run_variants=False,
    )
    ids = [c["id"] for c in json.loads((d / "run.json").read_text())["caveats"]]
    assert "composer-v0-not-method" not in ids and "variant-outcomes" not in ids


def test_report_caveats_rendered_from_run_json(run_dir):
    raw = json.loads((run_dir / "run.json").read_text())
    raw["caveats"] = [{"id": "x", "text": "A caveat that only exists in run.json."}]
    md = render(raw)
    caveats = md.split("## Caveats", 1)[1]
    assert "A caveat that only exists in run.json." in caveats
    assert "structural" not in caveats
    raw["caveats"] = []
    assert "None recorded." in render(raw).split("## Caveats", 1)[1]


def test_inputs_are_snapshotted_with_hashes(run_dir):
    run = BenchRun.model_validate_json((run_dir / "run.json").read_text())
    inp = run.inputs
    assert inp is not None
    assert set(inp.cases) == {"dev-lit-evidence"}
    files = [inp.suite_manifest, *inp.cases.values(), inp.agent_spec, inp.variant_set]
    files.append(inp.variant_log)
    for f in files:
        assert f is not None
        copy = run_dir / f.path
        assert copy.read_bytes() == (SUITE_DIR / f.source).read_bytes()
        assert f.sha256.startswith("sha256:")
    assert inp.metric_profile is None and inp.preregistration is None


def test_in_memory_profile_is_snapshotted(tmp_path):
    d = run_bench(
        SUITE_DIR,
        runs_dir=tmp_path,
        run_id="p",
        case_ids=["dev-lit-evidence"],
        designers=["deterministic-template"],
        run_variants=False,
        profile=MetricProfile(name="mine", weights={"integrity.provenance_complete": 1.0}),
    )
    run = BenchRun.model_validate_json((d / "run.json").read_text())
    assert run.inputs and run.inputs.metric_profile
    snap = MetricProfile.load(d / run.inputs.metric_profile.path)
    assert snap.profile_hash() == run.config.metric_profile.hash  # type: ignore[union-attr]


def test_v2_run_migrates_to_v3(run_dir):
    raw = json.loads((run_dir / "run.json").read_text())
    for k in ("inputs", "caveats", "migrated_from"):
        raw.pop(k)
    raw["schema_version"] = "kestrel.bench_run/v2"
    raw["environment"]["git_commit"] = "HEAD"
    run = load_bench_run(raw)
    assert run.migrated_from == "kestrel.bench_run/v2"
    assert run.environment.git_commit is None and run.inputs is None
    assert len(run.caveats) == 4  # the fixed list v2 reports showed
    assert migrate_run({"schema_version": "x"}) == {"schema_version": "x"}


def test_bench_run_rejects_bad_git_commit(run_dir):
    raw = json.loads((run_dir / "run.json").read_text())
    raw["environment"]["git_commit"] = "HEAD"
    with pytest.raises(ValueError, match="git_commit"):
        BenchRun.model_validate(raw)


# ------------------------------------------------------------------ agent_runs manifest


def test_agent_runs_manifest_maps_ids_to_files(run_dir):
    run = json.loads((run_dir / "run.json").read_text())
    adir = run_dir / "agent_runs" / "dev-lit-evidence" / "kestrel-composer-v0"
    m = AgentRunsManifest.model_validate_json((adir / "manifest.json").read_text())
    ran = {
        d["variant_id"]
        for d in run["detections"]["dev-lit-evidence"]["kestrel-composer-v0"]
        if d["outcome"] != "error"
    }
    assert set(m.variants) == ran
    assert any(":" in vid for vid in m.variants)
    for name in [m.reference, *m.variants.values()]:
        assert (adir / name).is_file()
    assert {p.name for p in adir.glob("*.json")} == {
        "manifest.json",
        m.reference,
        *m.variants.values(),
    }


def test_variant_file_names_are_safe_and_unique():
    names = variant_file_names(["a:b", "a_b", "x/../y", "ok"])
    assert names["a:b"] == "variant__a_b.json"
    assert names["a_b"] != names["a:b"] and names["a_b"].startswith("variant__a_b__")
    assert "/" not in names["x/../y"]
    assert len(set(names.values())) == 4


# ------------------------------------------------------------------ CLI


def test_cli_serve_refuses_non_loopback(tmp_path):
    r = runner.invoke(app, ["serve", "--runs-dir", str(tmp_path), "--host", "0.0.0.0"])
    assert r.exit_code != 0


def test_cli_runs_list(run_dir, tmp_path):
    runs = run_dir.parent
    (runs / "half-written").mkdir(exist_ok=True)
    r = runner.invoke(app, ["runs", "list", "--runs-dir", str(runs)])
    assert r.exit_code == 0, r.output
    line = next(ln for ln in r.output.splitlines() if ln.startswith("m "))
    assert "kestrel-design-bench-fixtures@0.1.0" in line and "[synthetic_fixture]" in line
    assert "1 dev / 0 held-out" in line and "kestrel-composer-v0" in line
    assert "half-written  ERROR: no run.json" in r.output
    r = runner.invoke(app, ["runs", "list", "--runs-dir", str(tmp_path / "none")])
    assert r.exit_code == 0 and "No runs" in r.output


def test_cli_report_no_write_is_read_only(run_dir):
    report = run_dir / "report.md"
    report.write_text("# hand-edited report\n")
    before = report.stat().st_mtime_ns
    args = ["bench", "report", "--run", str(run_dir), "--no-write"]
    r = runner.invoke(app, args)
    assert r.exit_code == 0 and r.output.strip() == "# hand-edited report"
    assert report.read_text() == "# hand-edited report\n" and report.stat().st_mtime_ns == before
    report.unlink()
    r = runner.invoke(app, args)
    assert r.exit_code == 1 and not report.exists()
    # Without --no-write the report is regenerated (previous behaviour).
    r = runner.invoke(app, ["bench", "report", "--run", str(run_dir)])
    assert r.exit_code == 0 and report.read_text().startswith("# Kestrel Design Bench run")


def test_cli_run_agent_exposes_aut_spend_cap():
    r = runner.invoke(app, ["run-agent", "--help"])
    assert r.exit_code == 0
    assert "--max-usd" in r.output
    assert "--max-wall-s" in r.output
    command = get_command(app).commands["run-agent"]
    options = {opt for param in command.params for opt in param.opts}
    assert {
        "--stop-if-usage-unposted", "--cancel-when-child", "--max-children",
        "--span-addendum", "--repeats", "--out-dir",
    } <= options
    with command.make_context(
        "run-agent", ["--artifact", "unused.json", "--stop-if-usage-unposted"]
    ) as ctx:
        assert ctx.params["stop_if_usage_unposted"] is True


@pytest.mark.parametrize("kind", ["run", "agent-runs-manifest"])
def test_cli_schema_run(kind):
    r = runner.invoke(app, ["schema", kind])
    assert r.exit_code == 0
    assert json.loads(r.output)["type"] == "object"


@pytest.mark.parametrize("kind", ["evidence", "secondary-decision-policy"])
def test_cli_schema_rejects_unavailable_kinds(kind):
    r = runner.invoke(app, ["schema", kind])
    assert r.exit_code == 2, r.exception
    assert f"unknown schema '{kind}'" in r.output
