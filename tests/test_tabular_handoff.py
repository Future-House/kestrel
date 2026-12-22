"""Offline coverage of the local pipeline row count check and its review export."""

import hashlib
import json
import re
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.pipelines import PythonStageExecutor, run_pipeline_stage
from kestrel.verification import Status

PACKAGE = Path(__file__).resolve().parents[1] / "examples/pipelines/table-profile"
TABLE = "measurements.csv"
PROFILE = "column_profile.json"


def _receipt(root: Path) -> Path:
    return root / "profile-table/log/stage_run.json"


def test_cli_row_count_and_repair(tmp_path, monkeypatch):
    scripts = tmp_path / "scripts"
    shutil.copytree(PACKAGE / "files/scripts", scripts)
    monkeypatch.syspath_prepend(str(scripts))
    import table_workflow

    runner = CliRunner()

    def invoke(case, *, advisory=False, auto_review=False):
        out = tmp_path / case
        result = runner.invoke(app, [
            "pipeline", "run-stage", str(PACKAGE), "profile-table",
            "--output-dir", str(out), "--executor", "python:table_workflow:profile_stage",
            "--csv-row-count", TABLE, PROFILE, *(["--advisory"] if advisory else []),
            *(["--review"] if auto_review else []),
        ])
        assert result.exit_code == 0, result.output
        record = json.loads(_receipt(out).read_bytes())
        finding, = record["handoff_audit"]["findings"]
        for role, digest in (
            ("table", record["input_checksums"][TABLE]),
            ("profile", record["output_checksums"][PROFILE]),
        ):
            evidence = finding["evidence"][role]
            assert "sha256:" + evidence["sha256"] == digest
            examined = Path(evidence["path"]).read_bytes()
            assert hashlib.sha256(examined).hexdigest() == evidence["sha256"]
        assert record["run_id"] in finding["subject_id"]
        return result, finding

    original = table_workflow.profile_stage
    _, clean = invoke("clean", auto_review=True)
    auto_review = _receipt(tmp_path / "clean").with_name("review.html")
    assert clean["subject_id"] in auto_review.read_text()
    assert clean["status"] == "passed"

    def exploratory(context):
        result = original(context)
        claim = json.loads(result[PROFILE])
        claim["exploratory"] = {"complete_case_n": 2}
        return {PROFILE: json.dumps(claim)}

    monkeypatch.setattr(table_workflow, "profile_stage", exploratory)
    _, explored = invoke("exploratory")
    assert explored["status"] == "passed"

    def wrong(context):
        result = original(context)
        claim = json.loads(result[PROFILE])
        claim["n_rows"] += 1
        return {PROFILE: json.dumps(claim)}

    monkeypatch.setattr(table_workflow, "profile_stage", wrong)
    quiet, _ = invoke("quiet-discrepancy")
    assert quiet.stderr == ""
    failed, mismatch = invoke("discrepancy", advisory=True)
    assert mismatch["status"] == "failed"
    assert mismatch["next_action"] in failed.stderr

    monkeypatch.setattr(table_workflow, "profile_stage", original)
    _, repaired = invoke("repaired")
    assert repaired["status"] == "passed"
    assert repaired["evidence"]["profile"]["sha256"] == clean["evidence"]["profile"]["sha256"]

    # Editing the mutable log copy after freeze cannot change the examined version.
    (_receipt(tmp_path / "discrepancy").parent / PROFILE).write_text('{"n_rows":0}')
    review = tmp_path / "review.html"
    result = runner.invoke(app, [
        "run", "review", str(review),
        *[arg for case in ("clean", "discrepancy", "repaired")
          for arg in ("--stage-run", str(_receipt(tmp_path / case)))],
    ])
    assert result.exit_code == 0, result.output
    html = review.read_text()
    assert mismatch["evidence"]["profile"]["sha256"] in html
    payload = json.loads(re.search(r'<script[^>]*id="payload"[^>]*>(.*?)</script>', html, re.S)[1])
    rows = payload["experiment"]["runs"]
    assert [row["final_check"] for row in rows] == ["passed", "failed", "passed"]
    assert [row["arm"] for row in rows] == ["record-only", "advisory", "record-only"]
    assert [row["id"] for row in rows] == [
        finding["subject_id"] for finding in (clean, mismatch, repaired)
    ]
    assert all(row["wall_seconds"] is not None and row["session"] is None for row in rows)


@pytest.mark.parametrize(
    ("mode", "expected"), [
        ("unsupported", Status.UNVERIFIED),
        ("missing", Status.UNVERIFIED),
        ("changed_input", Status.ERROR),
    ],
)
def test_incomplete_evidence(tmp_path, mode, expected):
    package = tmp_path / "package"
    shutil.copytree(PACKAGE, package)

    def execute(context):
        if mode == "changed_input":
            context.inputs[TABLE].write_text("x\n0\n")
        if mode == "missing":
            return {}
        return {PROFILE: '{"n_rows":1.5}' if mode == "unsupported" else '{"n_rows":1}'}

    out = tmp_path / "output"
    record = run_pipeline_stage(
        package, "profile-table", output_dir=out, executor=PythonStageExecutor(execute),
        csv_row_count=(TABLE, PROFILE),
    )
    assert record.handoff_audit.findings[0].status == expected
    saved = json.loads(_receipt(out).read_bytes())
    assert saved["handoff_audit"]["findings"][0]["status"] == expected
    if mode == "changed_input":
        evidence = record.handoff_audit.findings[0].evidence["table"]
        assert evidence.state == "unavailable"
        assert record.input_checksums[TABLE] in evidence.detail


def test_directly_authored_profile_cannot_supply_stage_provenance(tmp_path):
    log = _receipt(tmp_path).parent
    log.mkdir(parents=True)
    (log / PROFILE).write_text('{"n_rows":6}')
    with pytest.raises(FileExistsError):
        run_pipeline_stage(
            PACKAGE, "profile-table", output_dir=tmp_path,
            executor=PythonStageExecutor(lambda _: {}),
            csv_row_count=(TABLE, PROFILE),
        )
    assert not _receipt(tmp_path).exists()
