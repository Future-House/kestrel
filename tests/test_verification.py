import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.verification import Audit, Finding, Project, Result, Span, Status, Verifier, audit
from kestrel.verification.builtins import BUILTINS

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "verification"


def _run(project: Path, *options: str) -> dict:
    result = CliRunner().invoke(app, ["verify", "audit", str(project), "--json", *options])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def test_audit_records_defects_missing_evidence_and_recovery(tmp_path):
    root = shutil.copytree(EXAMPLE, tmp_path / "study")
    project = root / "kestrel.verify.json"
    citation = root / "citation.json"
    source = root / "source.txt"
    splits = root / "splits.json"
    initial = _run(project)
    assert [f["status"] for f in initial["findings"]] == ["passed", "passed"]
    assert initial["elapsed_seconds"] >= 0
    assert (
        initial["findings"][0]["evidence"]["source"]["sha256"]
        == hashlib.sha256(source.read_bytes()).hexdigest()
    )
    assert _run(project, "--changed", "not-declared.txt")["findings"] == []

    citation.write_text('{"quote":"The analysis included 33 records after exclusions."}')
    splits.write_text('{"development":["a","b"],"confirmation":["b"]}')
    defects = _run(project)["findings"]
    assert [f["status"] for f in defects] == ["failed", "failed"]
    assert [f["verifier_method"] for f in defects] == ["deterministic", "deterministic"]

    source.unlink()
    partial = _run(project, "--changed", str(citation))
    assert partial["changed_path"] == "citation.json"
    (missing,) = partial["findings"]
    assert missing["status"] == "unverified"
    assert missing["evidence"]["source"]["state"] == "missing"
    assert missing["outcome"] == {"verdict": "undetermined", "assessment": "missing_evidence"}
    missing.pop("outcome")
    assert Audit.model_validate(partial).findings[0].outcome.assessment == "missing_evidence"
    source.touch()
    inconclusive = _run(project, "--changed", "citation.json")
    (empty,) = inconclusive["findings"]
    assert empty["outcome"] == {"verdict": "undetermined", "assessment": "inconclusive"}
    empty.pop("outcome")
    assert Audit.model_validate(inconclusive).findings[0].outcome.assessment == "unspecified"
    source.unlink()
    source.mkdir()
    (unreadable,) = _run(project, "--changed", "source.txt")["findings"]
    assert unreadable["status"] == "error"
    assert unreadable["outcome"] == {"verdict": "undetermined", "assessment": "technical_error"}
    assert unreadable["evidence"]["source"]["state"] == "unavailable"
    source.rmdir()
    for path in (source, citation, splits):
        shutil.copyfile(EXAMPLE / path.name, path)
    # Adding unrelated text and reordering IDs do not change the checks' meaning.
    source.write_bytes(source.read_bytes() + b"\nAn unrelated sentence.\n")
    splits.write_text('{"development":["example-02","example-01"],"confirmation":["example-03"]}')
    recovered = _run(project)
    assert [f["status"] for f in recovered["findings"]] == ["passed", "passed"]
    assert recovered["protocol_sha256"] == initial["protocol_sha256"]
    assert recovered["findings"][0]["evidence"] != initial["findings"][0]["evidence"]


def test_quote_span_locates_checked_bytes_and_rejects_invented_ranges(tmp_path):
    root = shutil.copytree(EXAMPLE, tmp_path / "study")
    source = root / "source.txt"
    source.write_text("Résumé line\nThe analysis included 32 records after exclusions.\n")
    (quote, splits) = _run(root / "kestrel.verify.json")["findings"]
    (span,) = quote["spans"]
    data = source.read_bytes()
    assert span["role"] == "source" and span["line"] == 2
    assert (
        data[span["start"] : span["end"]].decode()
        == json.loads((root / "citation.json").read_text())["quote"]
    )
    assert splits["spans"] is None
    (root / "citation.json").write_text('{"quote": "absent"}')
    assert _run(root / "kestrel.verify.json")["findings"][0]["spans"] is None

    project = Project.model_validate_json((root / "kestrel.verify.json").read_bytes())
    for invented in (
        Span(role="source", start=0, end=len(data) + 1, line=1),
        Span(role="citation", start=0, end=0, line=1),
    ):
        check = Verifier(
            "deterministic",
            ("source",),
            "Test.",
            lambda _, s=invented: Result(status=Status.PASSED, detail="ok", spans=[s]),
        )
        registry = {**BUILTINS, "exact_quote/v1": check}
        assert audit(project, root, registry).findings[0].status is Status.ERROR

    legacy = {**quote, "status": "passed", "outcome": None}
    legacy.pop("spans")
    assert Finding.model_validate(legacy).spans is None
    with pytest.raises(ValueError, match="span"):
        Finding.model_validate({**legacy, "spans": [{**span, "role": "missing"}]})
    with pytest.raises(ValueError, match="span end"):
        Span(role="source", start=4, end=3, line=1)


@pytest.mark.parametrize("invalid_seconds", [-1, float("inf"), float("nan")])
def test_trajectory_rejects_invalid_audit_timing_and_keeps_valid_records(tmp_path, invalid_seconds):
    good = {**_run(EXAMPLE / "kestrel.verify.json"), "elapsed_seconds": 0.25}
    bad = {**good, "elapsed_seconds": invalid_seconds}
    entries = [{"type": "session", "version": 3, "id": "test"}]
    for payload, entry_id, parent in [(bad, "bad", None), (good, "good", "bad")]:
        entries.append(
            {
                "type": "custom",
                "id": entry_id,
                "parentId": parent,
                "customType": "kestrel.audit/v1",
                "data": {"audit": payload},
            }
        )
    session = tmp_path / "session.jsonl"
    session.write_text("".join(json.dumps(entry) + "\n" for entry in entries))
    result = CliRunner().invoke(app, ["verify", "trajectory", str(session), "--publication"])
    assert result.exit_code == 0, result.output
    summary = json.loads(result.stdout)["summary"]
    assert summary["monitor_outcomes"] == {"unavailable": 1, "checked": 1}
    assert summary["audit_seconds_sum"] == 0.25
    assert summary["finding_counts"] == {"passed": 2}


def test_bad_scope_path_and_evidence_do_not_pass(tmp_path):
    root = shutil.copytree(EXAMPLE, tmp_path / "study")
    project = root / "kestrel.verify.json"
    (root / "source.txt").unlink()
    outside = tmp_path / "outside.txt"
    outside.write_text("not evidence")
    (root / "source.txt").symlink_to(outside)
    (finding,) = _run(project, "--changed", "citation.json")["findings"]
    assert finding["status"] == "error"
    assert finding["evidence"]["source"]["sha256"] is None
    (root / "splits.json").write_text('{"development":[],"confirmation":[]}')
    (finding,) = _run(project, "--changed", "splits.json")["findings"]
    assert finding["status"] == "error"
    config = json.loads(project.read_bytes())
    config["subjects"][0]["kind"] = "typo"
    project.write_text(json.dumps(config))
    result = CliRunner().invoke(app, ["verify", "audit", str(project), "--json"])
    assert result.exit_code == 2
    assert not result.stdout
    assert "subject kinds" in result.stderr


def test_custom_verifier_and_model_assurance_are_explicit():
    config = json.loads((EXAMPLE / "kestrel.verify.json").read_bytes())
    config["protocol"]["requirements"][0]["verifier"] = "context-review/v1"
    project = Project.model_validate(config)
    check = Verifier(
        "model_assisted",
        ("source",),
        "Simulated opinion; requires expert adjudication.",
        lambda _: Result(status=Status.REQUIRES_REVIEW, detail="Check scope of the claim."),
    )
    results = audit(project, EXAMPLE, dict(BUILTINS, **{"context-review/v1": check})).findings
    assert results[0].status is Status.REQUIRES_REVIEW
    assert results[0].outcome.assessment == "human_review"
    assert results[0].verifier_method == "model_assisted"
    overclaim = Verifier(
        check.method,
        check.roles,
        check.limitation,
        lambda _: Result(status=Status.FAILED, detail="Uncalibrated opinion."),
    )
    results = audit(project, EXAMPLE, {**BUILTINS, "context-review/v1": overclaim}).findings
    assert results[0].status is Status.ERROR
    assert results[1].status is Status.PASSED


def test_pi_extension_is_discoverable():
    result = CliRunner().invoke(app, ["verify", "pi-extension"])
    assert result.exit_code == 0, result.output
    assert Path(result.stdout.strip()).is_file()


@pytest.mark.skipif(not os.environ.get("KESTREL_TEST_PI"), reason="requires opt-in and Pi 1.8")
def test_pi_records_failure_and_recovery_without_blocking_write(tmp_path):
    root = shutil.copytree(EXAMPLE, tmp_path / "study")
    runner = CliRunner().invoke(app, ["verify", "pi-extension"])
    session = tmp_path / "session.jsonl"
    fixture = Path(__file__).resolve().parent / "fixtures" / "verification_pi_provider.ts"
    pi = shutil.which("pi")
    assert pi, "Install Pi before enabling KESTREL_TEST_PI"
    env = {
        "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
        "HOME": str(tmp_path),
        "PYTHONPATH": str(EXAMPLE.parents[1] / "src"),
        "KESTREL_SKIP_DOTENV": "1",
    }
    result = subprocess.run(
        [
            pi,
            "--offline",
            "--no-extensions",
            "-e",
            str(fixture),
            "-e",
            runner.stdout.strip(),
            "--kestrel-project",
            "kestrel.verify.json",
            "--kestrel-advisory",
            "--model",
            "kestrel-fixture/scripted",
            "--tools",
            "write",
            "--mode",
            "json",
            "--session",
            str(session),
            "Run the scripted citation writes.",
        ],
        cwd=root,
        env=env,
        text=True,
        capture_output=True,
        timeout=25,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout[-3000:]
    events = [json.loads(line) for line in result.stdout.splitlines()]
    writes = [e for e in events if e.get("type") == "tool_execution_end"]
    assert [e["isError"] for e in writes] == [False] * 4
    assert "Kestrel verification" in json.dumps(writes[0]["result"])
    assert "Kestrel verification" not in json.dumps(writes[1]["result"])
    entries = [json.loads(line) for line in session.read_text().splitlines()]
    audits = [e["data"] for e in entries if e.get("customType") == "kestrel.audit/v1"]
    assert [a["toolCallId"] for a in audits] == [f"scripted-write-{i}" for i in range(3)]
    assert [a["audit"]["findings"][0]["status"] for a in audits] == ["failed", "passed", "failed"]
    assert audits[2]["audit"]["findings"][0]["subject_id"] == "extraction-evaluation"
    assert _run(root / "kestrel.verify.json")["findings"][0]["status"] == "passed"
    result = CliRunner().invoke(app, ["verify", "trajectory", str(session), "--json"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    summary = report["publication"]["summary"]
    assert summary["assistant_messages"] == 5
    assert summary["messages_with_token_total"] == 4
    assert summary["catalog_estimated_usd_subtotal"] == 0.04
    assert summary["assistant_messages_without_cost"] == 1
    assert summary["monitor_outcomes"] == {"checked": 3, "no_matching_subject": 1}
    assert summary["finding_counts"] == {"failed": 2, "passed": 1}
    assert summary["probe_timed_records"] == 4
    assert summary["probe_seconds_sum"] >= summary["audit_seconds_sum"] > 0
    checks = [o for o in report["observations"] if o["kind"] == "verification"]
    assert all(check["tool_result_id"] for check in checks)
    assert checks[0]["audit"]["findings"][0]["evidence"]["source"]["path"] == "source.txt"
    subjects = {s["subject_id"]: s for s in report["subject_verification"]}
    assert subjects["sample-count"]["audit_ids"] == [check["id"] for check in checks[:2]]
    assert subjects["sample-count"]["exclusive_probes_timed"] == 2
    assert subjects["extraction-evaluation"]["exclusive_probes_timed"] == 1

    # A probe covering both subjects remains linked but must not be billed to both.
    shared = {
        "type": "custom",
        "id": "shared-control",
        "parentId": entries[-1]["id"],
        "customType": "kestrel.audit/v1",
        "data": {"audit": _run(root / "kestrel.verify.json"), "probeElapsedSeconds": 10.0},
    }
    result = CliRunner().invoke(app, ["verify", "trajectory", str(session), "--publication"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == report["publication"]
    assert "source.txt" not in result.stdout and "scripted" not in result.stdout
    with session.open("a") as stream:
        stream.write(json.dumps(shared) + "\n")
    result = CliRunner().invoke(app, ["verify", "trajectory", str(session), "--json"])
    assert result.exit_code == 0, result.output
    modified = json.loads(result.stdout)
    assert modified["publication"]["summary"]["probe_seconds_sum"] == pytest.approx(
        summary["probe_seconds_sum"] + 10.0
    )
    for subject in modified["subject_verification"]:
        before = subjects[subject["subject_id"]]
        assert subject["audit_ids"] == [*before["audit_ids"], "shared-control"]
        assert subject["exclusive_probe_seconds_sum"] == before["exclusive_probe_seconds_sum"]
