"""Pipeline packages: import, new, validate, pin, export, and the Kosmos stage task (offline)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.execution.runner import AgentIncomplete
from kestrel.models.handoff import HandoffManifest, HandoffOutput
from kestrel.pipelines import (
    PipelineError,
    PipelineManifest,
    build_stage_task,
    export_package,
    import_pipeline,
    inspect_source,
    load_manifest,
    load_provenance,
    new_pipeline,
    pin_package,
    validate_package,
)
from kestrel.pipelines.package import dump_yaml
from kestrel.stages.promote import sha256_file

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples" / "pipelines" / "table-profile"

SCRIPT = """import os
import re
from pathlib import Path
import requests_like_client

PROMPT = "run_prompt.md"
FILES = ["schema.json", "data/table.csv", "extra_input.tsv"]
KEY = os.environ.get("SERVICE_API_KEY")
"""


def _snapshot(root: Path) -> dict[str, tuple[str, int]]:
    out = {}
    for p in sorted(root.rglob("*")):
        st = p.lstat()
        if p.is_symlink():
            out[p.relative_to(root).as_posix()] = (os.readlink(p), st.st_mtime_ns)
        elif p.is_file():
            out[p.relative_to(root).as_posix()] = (
                hashlib.sha256(p.read_bytes()).hexdigest(),
                st.st_mtime_ns,
            )
    return out


@pytest.fixture
def source(tmp_path: Path) -> Path:
    src = tmp_path / "project"
    (src / "data").mkdir(parents=True)
    (src / "run_prompt.md").write_text(
        "Study [TRAIT_NAME]. Read schema.json and table.csv. Write result.json.\n",
        encoding="utf-8",
    )
    (src / "schema.json").write_text('{"type": "object"}\n', encoding="utf-8")
    (src / "data" / "table.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (src / "submit.py").write_text(SCRIPT, encoding="utf-8")
    (src / ".env").write_text("SERVICE_API_KEY=do-not-copy\n", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    (src / "linked.txt").symlink_to(outside)
    return src


def _mapping(**overrides) -> PipelineManifest:
    raw = {
        "pipeline_id": "demo-import",
        "title": "Demo import",
        "description": "Synthetic two-stage pipeline imported for tests.",
        "harness": "Kosmos",
        "stages": [
            {
                "stage_id": "extract",
                "instructions": ["run_prompt.md"],
                "parameters": [{"name": "TRAIT_NAME", "placeholder": "[TRAIT_NAME]"}],
                "inputs": [
                    {"name": "schema.json", "path": "schema.json"},
                    {"name": "table.csv", "path": "data/table.csv"},
                ],
                "produces": ["result.json"],
            },
            {
                "stage_id": "review",
                "instructions": ["run_prompt.md"],
                "consumes": [{"stage": "extract", "name": "result.json"}],
                "parameters": [{"name": "TRAIT_NAME", "placeholder": "[TRAIT_NAME]"}],
            },
        ],
        "include": ["submit.py"],
        "requirements": {"credentials": ["SERVICE_API_KEY"]},
    }
    raw.update(overrides)
    return PipelineManifest.model_validate(raw)


# ---------------------------------------------------------------- inspect / import


def test_inspect_proposes_without_writing(source: Path, tmp_path: Path) -> None:
    before = _snapshot(tmp_path)
    proposal = inspect_source(source)
    assert _snapshot(tmp_path) == before
    stage = proposal.mapping.stages[0]
    assert stage.instructions == ["run_prompt.md"]
    assert {i.path for i in stage.inputs} == {"schema.json", "data/table.csv"}
    assert [p.name for p in stage.parameters] == ["TRAIT_NAME"]
    assert proposal.mapping.include == ["submit.py"]
    req = proposal.mapping.requirements
    assert req.credentials == ["SERVICE_API_KEY"]
    assert req.packages == ["requests_like_client"]
    text = "\n".join(proposal.findings)
    assert "symlink skipped: linked.txt" in text
    assert "excluded (secret-like" in text and ".env" in text
    assert "referenced but not found: extra_input.tsv" in text
    assert "do-not-copy" not in text + dump_yaml(proposal.mapping)


def test_import_creates_self_contained_copy(source: Path, tmp_path: Path) -> None:
    before = _snapshot(source)
    root = tmp_path / "pipelines"
    report = import_pipeline(source, _mapping(), root)
    assert _snapshot(source) == before
    pkg = Path(report.pipeline_dir)
    assert pkg == (root / "demo-import").resolve()
    rep = validate_package(pkg)
    assert rep.ok, rep.errors
    assert not (pkg / "files" / ".env").exists()
    assert "do-not-copy" not in "".join(p.read_text() for p in pkg.rglob("*") if p.is_file())
    manifest = load_manifest(pkg)
    prov = load_provenance(pkg)
    assert prov.origin == "import" and prov.source and prov.source.git_commit is None
    for f in manifest.files:
        assert f.sha256 == sha256_file(source / f.path) == prov.source_files[f.path]
    assert (pkg / "SKILL.md").read_text().startswith("---\nname: demo-import\n")
    readme = (pkg / "README.md").read_text()
    assert "SERVICE_API_KEY" in readme and "new context" in readme
    assert any("requests_like_client" in w for w in report.warnings)


def test_source_unavailable_after_import_and_kosmos_fake_upload(
    source: Path, tmp_path: Path
) -> None:
    from tests.test_kosmos_logs import PROJECT, FakeKosmos, _agent

    pkg = Path(import_pipeline(source, _mapping(), tmp_path / "out").pipeline_dir)
    shutil.rmtree(source)
    assert validate_package(pkg).ok
    st = build_stage_task(pkg, "extract", params={"TRAIT_NAME": "LDL levels"})
    assert "Study LDL levels." in st.task.prompt and "[TRAIT_NAME]" not in st.task.prompt
    paths = [Path(a["path"]) for a in st.task.context["attachments"]]
    assert all(p.is_relative_to(pkg) and p.is_file() for p in paths)
    assert set(st.input_checksums) == {"schema.json", "table.csv"}

    fake = FakeKosmos()
    agent = _agent(
        fake,
        tmp_path,
        project_id=PROJECT,
        persona_id="persona-1",
        complete_log_dir=tmp_path / "log",
    )
    # The fake session never reports completion; this test checks upload and send only.
    with pytest.raises(AgentIncomplete):
        agent.run(st.task)
    assert [u["name"] for u in fake.uploads] == ["schema.json", "table.csv"]
    assert all(Path(u["path"]).is_relative_to(pkg) for u in fake.uploads)
    assert fake.sends == 1 and fake.last_message.startswith("Study LDL levels.")
    assert str(pkg) not in fake.last_message


def test_import_refuses_collision(source: Path, tmp_path: Path) -> None:
    root = tmp_path / "out"
    pkg = Path(import_pipeline(source, _mapping(), root).pipeline_dir)
    before = _snapshot(pkg)
    with pytest.raises(PipelineError, match="already exists"):
        import_pipeline(source, _mapping(), root)
    assert _snapshot(pkg) == before
    assert sorted(p.name for p in root.iterdir()) == ["demo-import"]


def test_import_rejects_output_inside_source(source: Path, tmp_path: Path) -> None:
    before = _snapshot(source)
    with pytest.raises(PipelineError, match="inside the source"):
        import_pipeline(source, _mapping(), source / "out")
    alias = tmp_path / "alias"
    alias.symlink_to(source, target_is_directory=True)
    with pytest.raises(PipelineError, match="inside the source"):
        import_pipeline(source, _mapping(), alias)
    with pytest.raises(PipelineError, match="inside the source"):
        import_pipeline(alias, _mapping(), source)
    assert _snapshot(source) == before


@pytest.mark.parametrize("bad", ["../outside.txt", "/etc/hosts", "a/../b", ".env", "x\\y"])
def test_mapping_rejects_unsafe_paths(bad: str) -> None:
    with pytest.raises(ValueError):
        _mapping(include=[bad])


def test_import_rejects_symlinks(source: Path, tmp_path: Path) -> None:
    with pytest.raises(PipelineError, match="symlink"):
        import_pipeline(source, _mapping(include=["linked.txt"]), tmp_path / "out")
    real = tmp_path / "realdir"
    real.mkdir()
    (real / "f.txt").write_text("x", encoding="utf-8")
    (source / "dirlink").symlink_to(real, target_is_directory=True)
    with pytest.raises(PipelineError, match="symlink"):
        import_pipeline(source, _mapping(include=["dirlink/f.txt"]), tmp_path / "out")
    assert not (tmp_path / "out" / "demo-import").exists()


def test_import_reports_missing_dependency(source: Path, tmp_path: Path) -> None:
    with pytest.raises(PipelineError, match=re.escape("extra_input.tsv")):
        import_pipeline(source, _mapping(include=["submit.py", "extra_input.tsv"]), tmp_path / "o")
    assert not (tmp_path / "o" / "demo-import").exists()


def test_import_records_git_commit_and_dirty_paths(source: Path, tmp_path: Path) -> None:
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.org", "-C", str(source)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "run_prompt.md", "schema.json", "data", "submit.py"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "init"], check=True)
    (source / "schema.json").write_text('{"type": "array"}\n', encoding="utf-8")
    pkg = Path(import_pipeline(source, _mapping(), tmp_path / "o").pipeline_dir)
    info = load_provenance(pkg).source
    assert info and info.git_commit and len(info.git_commit) == 40
    assert info.git_dirty_paths == ["schema.json"]


def test_cli_import_uses_default_root(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    mapping = tmp_path / "mapping.yaml"
    mapping.write_text(dump_yaml(_mapping()), encoding="utf-8")
    res = CliRunner().invoke(app, ["pipeline", "import", str(source), "--mapping", str(mapping)])
    assert res.exit_code == 0, res.output
    assert (work / ".kestrel" / "pipelines" / "demo-import" / "kestrel" / "pipeline.yaml").is_file()
    dup = mapping.read_text() + "pipeline_id: other\n"
    mapping.write_text(dup, encoding="utf-8")
    res = CliRunner().invoke(app, ["pipeline", "import", str(source), "--mapping", str(mapping)])
    assert res.exit_code == 1 and "duplicate keys" in res.output


# ---------------------------------------------------------------- new / pin / validate


def test_new_pipeline_edit_and_pin(tmp_path: Path) -> None:
    pkg = new_pipeline(
        tmp_path, "my-pipe", title="Mine", description="A new pipeline.", stages=["a", "b"]
    )
    assert validate_package(pkg).ok
    (pkg / "files" / "stages" / "a.md").write_text("Do the thing.\n", encoding="utf-8")
    rep = validate_package(pkg)
    assert rep.errors == ["changed since last pin: files/stages/a.md"]
    with pytest.raises(PipelineError):
        export_package(pkg, tmp_path / "exp")
    changes = pin_package(pkg)
    assert [c.path for c in changes] == ["stages/a.md"]
    assert validate_package(pkg).ok
    assert load_provenance(pkg).changes[-1].after == sha256_file(pkg / "files/stages/a.md")
    with pytest.raises(PipelineError, match="already exists"):
        new_pipeline(tmp_path, "my-pipe", title="x", description="y", stages=[])


def test_manifest_rejects_bad_stage_graph() -> None:
    with pytest.raises(ValueError, match="not an earlier stage"):
        _mapping(
            stages=[
                {
                    "stage_id": "a",
                    "instructions": ["p.md"],
                    "consumes": [{"stage": "b", "name": "x.json"}],
                }
            ]
        )
    with pytest.raises(ValueError, match="pipeline_id"):
        _mapping(pipeline_id="Bad_ID")


def test_imported_change_is_reported(source: Path, tmp_path: Path) -> None:
    pkg = Path(import_pipeline(source, _mapping(), tmp_path / "o").pipeline_dir)
    (pkg / "files" / "schema.json").write_text("{}\n", encoding="utf-8")
    pin_package(pkg)
    rep = validate_package(pkg)
    assert rep.ok and rep.modified_since_source == ["schema.json"]
    assert sha256_file(source / "schema.json") == load_provenance(pkg).source_files["schema.json"]


# ---------------------------------------------------------------- export


def test_demo_is_valid() -> None:
    rep = validate_package(DEMO)
    assert rep.ok and not rep.warnings, rep


def test_export_demo_and_run_without_kestrel(tmp_path: Path) -> None:
    before = _snapshot(DEMO)
    (tmp_path / "copy").mkdir()
    dest = export_package(DEMO, tmp_path / "copy" / "table-profile")
    assert _snapshot(DEMO) == before
    assert validate_package(dest).ok
    assert {k: v[0] for k, v in _snapshot(dest).items()} == {k: v[0] for k, v in before.items()}
    probe = subprocess.run(
        [sys.executable, "-I", "-S", "-c", "import kestrel"], capture_output=True
    )
    assert probe.returncode != 0, "kestrel must not be importable in the isolated interpreter"
    profile = {
        "n_rows": 5,
        "columns": {
            "sample_id": {"n_missing": 0, "min": None, "max": None},
            "temperature_c": {"n_missing": 1, "min": 19.8, "max": 22.0},
            "ph": {"n_missing": 1, "min": 6.9, "max": 7.4},
            "site": {"n_missing": 0, "min": None, "max": None},
        },
    }
    out = tmp_path / "column_profile.json"
    out.write_text(json.dumps(profile), encoding="utf-8")
    cmd = [
        sys.executable,
        "-I",
        "-S",
        "files/scripts/check_profile.py",
        "files/data/measurements.csv",
        str(out),
    ]
    assert subprocess.run(cmd, cwd=dest, capture_output=True).returncode == 0
    profile["columns"]["ph"]["max"] = 7.5
    out.write_text(json.dumps(profile), encoding="utf-8")
    assert subprocess.run(cmd, cwd=dest, capture_output=True).returncode == 1

    # Disable site imports and environment settings but keep the portable script directory.
    workflow = [sys.executable, "-E", "-S", "files/scripts/table_workflow.py"]
    summary = tmp_path / "summary.md"
    for args in (
        ["profile", "files/data/measurements.csv", str(out)],
        ["summary", str(out), str(summary)],
        ["check-summary", str(out), str(summary)],
    ):
        subprocess.run(workflow + args, cwd=dest, capture_output=True, check=True)
    assert "temperature_c has 1 missing value, with a range of 19.8 to 22.0." in (
        summary.read_text()
    )


def test_export_refuses_existing_inside_and_missing_parent(tmp_path: Path) -> None:
    pkg = tmp_path / "table-profile"
    shutil.copytree(DEMO, pkg)
    (tmp_path / "taken").mkdir()
    with pytest.raises(PipelineError, match="already exists"):
        export_package(pkg, tmp_path / "taken")
    with pytest.raises(PipelineError, match="inside"):
        export_package(pkg, pkg / "files" / "nested")
    (tmp_path / "alias").symlink_to(pkg, target_is_directory=True)
    with pytest.raises(PipelineError, match="inside"):
        export_package(pkg, tmp_path / "alias" / "nested")
    with pytest.raises(PipelineError, match="does not exist"):
        export_package(pkg, tmp_path / "no" / "such" / "dest")
    dangling = tmp_path / "dangling"
    dangling.symlink_to(tmp_path / "nowhere")
    with pytest.raises(PipelineError, match="already exists"):
        export_package(pkg, dangling)


def test_export_detects_missing_undeclared_and_symlinked_files(tmp_path: Path) -> None:
    pkg = tmp_path / "table-profile"
    shutil.copytree(DEMO, pkg)
    (pkg / "notes.txt").write_text("private\n", encoding="utf-8")
    dest = export_package(pkg, tmp_path / "e1")
    assert not (dest / "notes.txt").exists()

    (pkg / "files" / "extra.csv").write_text("x\n", encoding="utf-8")
    with pytest.raises(PipelineError, match=re.escape("undeclared file: files/extra.csv")):
        export_package(pkg, tmp_path / "e2")
    (pkg / "files" / "extra.csv").unlink()

    (pkg / "files" / "link.csv").symlink_to(pkg / "files" / "data" / "measurements.csv")
    with pytest.raises(PipelineError, match="symlink"):
        export_package(pkg, tmp_path / "e3")
    (pkg / "files" / "link.csv").unlink()

    (pkg / "files" / "scripts" / "check_profile.py").unlink()
    with pytest.raises(
        PipelineError, match=re.escape("missing file: files/scripts/check_profile.py")
    ):
        export_package(pkg, tmp_path / "e4")
    assert not any((tmp_path / n).exists() for n in ("e2", "e3", "e4"))


# ---------------------------------------------------------------- stage tasks


def _handoff(dir_: Path, stage: str, name: str, body: str, *, pending: int = 0) -> Path:
    dir_.mkdir(parents=True, exist_ok=True)
    (dir_ / name).write_text(body, encoding="utf-8")
    man = HandoffManifest(
        producer="test",
        stage_id=stage,
        run_id="r1",
        outputs=[HandoffOutput(name=name, sha256=sha256_file(dir_ / name), path=name)],
        n_completed=1,
        n_pending=pending,
    )
    (dir_ / "handoff.json").write_text(man.model_dump_json(), encoding="utf-8")
    return dir_


def test_stage_task_consumes_checksummed_handoff(tmp_path: Path) -> None:
    from tests.test_kosmos_logs import FakeKosmos, _agent

    hand = _handoff(tmp_path / "h", "profile-table", "column_profile.json", '{"n_rows": 5}')
    with pytest.raises(PipelineError, match="handoffs: missing"):
        build_stage_task(DEMO, "write-summary")
    st = build_stage_task(DEMO, "write-summary", handoffs={"profile-table": hand})
    assert [a["name"] for a in st.task.context["attachments"]] == ["column_profile.json"]
    assert st.input_checksums["column_profile.json"] == sha256_file(hand / "column_profile.json")
    fake = FakeKosmos()
    aut = _agent(fake, tmp_path, complete_log_dir=tmp_path / "log")
    with pytest.raises(AgentIncomplete):
        aut.run(st.task)
    (uploaded,) = fake.uploads
    assert Path(uploaded["path"]).read_bytes() == b'{"n_rows": 5}'
    assert uploaded["name"] == "column_profile.json"
    assert fake.last_storage_ids == ["ds-1"]

    (hand / "column_profile.json").write_text('{"n_rows": 6}', encoding="utf-8")
    with pytest.raises(PipelineError, match="does not match"):
        build_stage_task(DEMO, "write-summary", handoffs={"profile-table": hand})
    pend = _handoff(tmp_path / "p", "profile-table", "column_profile.json", "{}", pending=1)
    with pytest.raises(PipelineError, match="pending"):
        build_stage_task(DEMO, "write-summary", handoffs={"profile-table": pend})
    wrong = _handoff(tmp_path / "w", "other", "column_profile.json", "{}")
    with pytest.raises(PipelineError, match="is for stage"):
        build_stage_task(DEMO, "write-summary", handoffs={"profile-table": wrong})


def test_validate_warns_about_schema_names_missing_from_stage_inputs(
    source: Path, tmp_path: Path,
) -> None:
    prompt = source / "run_prompt.md"
    prompt.write_text(
        'Study [TRAIT_NAME]. Read `schema.json`, "output-ledger.schema.json", '
        'and `summary_schema.json`. Write result.json.\n',
        encoding="utf-8",
    )
    mapping = _mapping()
    mapping.stages[0].runtime_inputs.append("output-ledger.schema.json")
    pkg = Path(import_pipeline(source, mapping, tmp_path / "o").pipeline_dir)
    result = CliRunner().invoke(app, ["pipeline", "validate", str(pkg)])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["errors"] == []
    assert report["warnings"] == [
        "stage 'extract': instructions reference undeclared schema input 'summary_schema.json'",
        "stage 'review': instructions reference undeclared schema input "
        "'output-ledger.schema.json'",
        "stage 'review': instructions reference undeclared schema input 'schema.json'",
        "stage 'review': instructions reference undeclared schema input 'summary_schema.json'",
    ]


def test_stage_task_parameters(source: Path, tmp_path: Path) -> None:
    pkg = Path(import_pipeline(source, _mapping(), tmp_path / "o").pipeline_dir)
    with pytest.raises(PipelineError, match="missing"):
        build_stage_task(pkg, "extract")
    with pytest.raises(PipelineError, match="unknown"):
        build_stage_task(pkg, "extract", params={"TRAIT_NAME": "x", "OTHER": "y"})
    res = CliRunner().invoke(
        app, ["pipeline", "stage-task", str(pkg), "extract", "--param", "TRAIT_NAME=x"]
    )
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["task"]["prompt"].startswith("Study x.")


def test_pipeline_pin_check_reports_drift_without_mutating(tmp_path: Path) -> None:
    pkg = new_pipeline(
        tmp_path, "check-pipe", title="Check", description="Pin check test.", stages=["a"]
    )
    clean_res = CliRunner().invoke(app, ["pipeline", "pin", str(pkg), "--check"])
    assert clean_res.exit_code == 0, clean_res.output
    assert json.loads(clean_res.output) == []

    # Edit a pinned file and verify --check exits non-zero without mutating any package files.
    (pkg / "files" / "stages" / "a.md").write_text("Edited instructions.\n", encoding="utf-8")
    before = _snapshot(pkg)
    drift_res = CliRunner().invoke(app, ["pipeline", "pin", str(pkg), "--check"])
    assert drift_res.exit_code == 1, drift_res.output
    drifted = json.loads(drift_res.output)
    assert [c["path"] for c in drifted] == ["stages/a.md"]
    assert _snapshot(pkg) == before

    # Running pin without --check updates pins and makes subsequent --check pass.
    pin_res = CliRunner().invoke(app, ["pipeline", "pin", str(pkg)])
    assert pin_res.exit_code == 0, pin_res.output
    after_res = CliRunner().invoke(app, ["pipeline", "pin", str(pkg), "--check"])
    assert after_res.exit_code == 0, after_res.output
    assert json.loads(after_res.output) == []
