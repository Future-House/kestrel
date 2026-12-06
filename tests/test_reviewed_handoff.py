"""Exercise the table example's public stage, audit, review, and report commands."""

import json
import os
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path
from zipfile import ZipFile

import pytest

from kestrel.pipelines import PythonStageExecutor, run_pipeline_stage

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/pipelines/table-profile"
PROFILE = "upstream/handoffs/profile-table/column_profile.json"
PRODUCER = "upstream/profile-table/log/stage_run.json"


def test_reviewed_table_handoff(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")

    def command(*args, scripts="pkg/files/scripts", exit_code=0):
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), scripts])}
        result = subprocess.run(
            [sys.executable, "-B", *map(str, args)], cwd=tmp_path, env=env,
            capture_output=True, text=True, timeout=20,
        )
        assert result.returncode == exit_code, result.stderr or result.stdout
        return result.stdout

    def kestrel(*args, **kwargs):
        return json.loads(command("-m", "kestrel", *args, **kwargs))

    def run_summary(package, out):
        return kestrel(
            "pipeline", "run-stage", package, "write-summary", "--output-dir", out,
            "--handoff", "profile-table=upstream/handoffs/profile-table",
            "--executor", "python:table_workflow:summary_stage", scripts=f"{package}/files/scripts",
        )

    def check_summary(out, *, exit_code):
        command("pkg/files/scripts/table_workflow.py", "check-summary", PROFILE,
                f"{out}/handoffs/write-summary/summary.md", exit_code=exit_code)

    def audit(name):
        result = kestrel("audit", "kestrel.verify.json", "--json",
                         "--registry", "table_verifiers:REGISTRY")
        (tmp_path / name).write_text(json.dumps(result))
        return result["findings"][0]

    def review(label, score, comment):
        package = tmp_path / f"review-{label}.zip"
        kestrel(
            "review", "export", f"pipeline:{PRODUCER}", "--runs-dir", ".", "--out", package,
            "--rubric", "pkg/files/checks/review-rubric.json",
            "--evidence", "pkg/files/checks/review-evidence.json",
        )
        with ZipFile(package) as bundle:
            assert (tmp_path / PROFILE).read_bytes() in [
                bundle.read(n) for n in bundle.namelist() if n.startswith("evidence/")
            ]
            workbook = tmp_path / f"review-{label}.xlsx"
            workbook.write_bytes(bundle.read("review.xlsx"))
        wb = openpyxl.load_workbook(workbook)
        wb["Package"]["B10"] = "Synthetic test reviewer"
        wb["Package"]["B11"] = date(2026, 1, 1)
        wb["Review"]["C2"] = score
        wb["Review"]["D2"] = comment
        wb.save(workbook)
        preview = kestrel("review", "import", workbook, "--runs-dir", ".")
        record = kestrel("review", "import", workbook, "--runs-dir", ".",
                         "--confirm", preview["confirmation"])
        return record

    def report(out, saved_audit, submission=None):
        args = ["--review-submission", submission["submission_id"]] if submission else []
        evidence = kestrel(
            "pipeline", "handoff-report", f"{out}/write-summary/log/stage_run.json",
            "column_profile.json", "--audit", saved_audit, "--runs-dir", ".", *args,
        )
        version = evidence["artifact"]["frozen_bytes_status"]
        review_status = evidence["review"]["status"]
        (tmp_path / f"{out}-{saved_audit}-{version}-{review_status}.json").write_text(
            json.dumps(evidence, indent=2)
        )
        return evidence

    command("-m", "kestrel", "pipeline", "export", EXAMPLE, "pkg")
    shutil.copyfile(tmp_path / "pkg/files/checks/kestrel.verify.json",
                    tmp_path / "kestrel.verify.json")
    original = kestrel(
        "pipeline", "run-stage", "pkg", "profile-table", "--output-dir", "upstream",
        "--executor", "python:table_workflow:profile_stage",
    )
    view_a = review("a", "1", "Temperature has one missing measurement; the profile agrees.")
    assert audit("audit-a.json")["status"] == "passed"

    command("-m", "kestrel", "pipeline", "export", "pkg", "baseline-pkg")
    script = tmp_path / "baseline-pkg/files/scripts/table_workflow.py"
    source = script.read_text()
    edit = source.replace('MISSING_COUNT_KEY = "n_missing"', 'MISSING_COUNT_KEY = "missing"')
    assert edit != source
    script.write_text(edit)
    kestrel("pipeline", "pin", "baseline-pkg")
    baseline = run_summary("baseline-pkg", "baseline")
    command("-m", "kestrel", "pipeline", "export", "baseline-pkg", "candidate-pkg")
    (tmp_path / "candidate-pkg/files/scripts/table_workflow.py").write_text(source)
    kestrel("pipeline", "pin", "candidate-pkg")
    candidate = run_summary("candidate-pkg", "candidate")
    check_summary("baseline", exit_code=1)
    check_summary("candidate", exit_code=0)
    assert "temperature_c has 0 missing" in (
        tmp_path / "baseline/handoffs/write-summary/summary.md"
    ).read_text()
    assert "temperature_c has 1 missing" in (
        tmp_path / "candidate/handoffs/write-summary/summary.md"
    ).read_text()
    assert baseline["input_checksums"] == candidate["input_checksums"]
    assert baseline["upstream_handoffs"] == candidate["upstream_handoffs"]
    assert baseline["package_manifest_sha256"] != candidate["package_manifest_sha256"]
    assert not list((tmp_path / "candidate").rglob("profile-table"))
    for run in (baseline, candidate):
        assert run["cost_usd"] == run["total_tokens"] == 0
        assert run["elapsed_seconds"] >= 0

    matched = report("baseline", "audit-a.json", view_a)
    a_sha = original["output_checksums"]["column_profile.json"]
    assert matched["artifact"]["sha256"] == a_sha
    assert matched["artifact"]["frozen_bytes_status"] == "matching"
    assert matched["artifact"]["supplied"] == "verified_copy"
    assert matched["artifact"]["confirmed_read"] == "not_observed"
    assert matched["audit"]["findings"][0]["version_status"] == "matching"
    assert matched["audit"]["findings"][0]["status"] == "passed"
    assert matched["review"]["status"] == "matching"
    assert report("candidate", "audit-a.json")["review"]["status"] == "missing"
    assert report("candidate", "missing.json")["audit"]["status"] == "unavailable"

    # Publish B at A's path deliberately, to exercise mistaken attribution by path alone.
    bad = json.loads((tmp_path / PROFILE).read_bytes())
    for column in bad["columns"].values():
        column["n_missing"] = 0
    replacement = run_pipeline_stage(
        tmp_path / "pkg", "profile-table", output_dir=tmp_path / "upstream",
        executor=PythonStageExecutor(lambda _: {"column_profile.json": json.dumps(bad)}),
    )
    assert replacement.status == "completed"
    b_sha = replacement.output_checksums["column_profile.json"]
    assert a_sha != b_sha
    run_summary("pkg", "changed")
    check_summary("changed", exit_code=0)
    # The same downstream check passes on B although the profile itself is wrong.
    assert (tmp_path / "changed/handoffs/write-summary/summary.md").read_bytes() == (
        tmp_path / "baseline/handoffs/write-summary/summary.md"
    ).read_bytes()
    assert audit("audit-b.json")["status"] == "failed"
    stale_audit = report("changed", "audit-a.json", view_a)
    assert stale_audit["audit"]["findings"][0]["version_status"] == "different_version"
    stale_review = report("changed", "audit-b.json", view_a)
    assert stale_review["artifact"]["sha256"] == b_sha
    assert stale_review["review"]["status"] == "different_version"
    assert stale_review["review"]["item"]["files"][0]["sha256"] == a_sha
    assert stale_review["audit"]["findings"][0]["version_status"] == "matching"
    assert stale_review["audit"]["findings"][0]["status"] == "failed"
    old_preview = kestrel("review", "import", "review-a.xlsx", "--runs-dir", ".", exit_code=1)
    assert any("Source evidence changed" in error for error in old_preview["errors"])

    table = tmp_path / "pkg/files/data/measurements.csv"
    table.rename(table.with_suffix(".absent"))
    assert audit("audit-no-table.json")["status"] == "unverified"
    table.with_suffix(".absent").rename(table)
    unavailable = report("changed", "audit-no-table.json", view_a)["audit"]["findings"][0]
    assert unavailable["version_status"] == "matching"
    assert unavailable["status"] == "unverified"

    view_b = review("b", "0", "The profile incorrectly reports no missing temperature values.")
    recovered = report("changed", "audit-b.json", view_b)
    assert recovered["review"]["status"] == "matching"
    assert recovered["audit"]["findings"][0]["status"] == "failed"
    historical = report("baseline", "audit-a.json", view_a)
    assert historical["review"] == matched["review"]
    assert historical["artifact"]["frozen_bytes_status"] == "different_version"
    assert historical["artifact"]["manifest_status"] == "different_version"
    assert kestrel("review", "submission", view_a["submission_id"], "--runs-dir", ".") == view_a
    history = kestrel("review", "summary", "table-profile-example", "v1", "--runs-dir", ".")
    assert {row["submission_id"] for row in history["history"]} == {
        view_a["submission_id"], view_b["submission_id"],
    }
    assert len(history["history"]) == 2
