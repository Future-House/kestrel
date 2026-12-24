"""Regression cases from the synthetic inventory stale-check pilot."""

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from shutil import copyfile

import pytest
from typer.testing import CliRunner

from kestrel.integrations.pi_session import read_pi_session
from kestrel.reports.protocol_review import write_review
from kestrel.reports.provenance import observation_ref
from kestrel.verification import Audit, audit
from kestrel.verification.builtins import BUILTINS
from kestrel.verification.run import (
    Approval,
    Mode,
    Run,
    app,
    confirmation_checks,
    finish_confirmation,
    project_version,
)

FIXTURES = Path(__file__).parent / "fixtures" / "inventory-review"
EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "inventory-review"
CLEAN_SHA = "72c19b1ad7b28190cfcfba1bb1ba7b1bcaa6567a2d804bbcf9ba8953b89d5410"
STALE_SHA = "f598fa11c077643ac2bac2081ab44faa9a82569c1fc6ccce53e6f9848140ef02"


def payload(report):
    return json.loads(
        re.search(
            r'<script id="payload" type="application/json">(.*?)</script>', report.read_text(), re.S
        )[1]
    )


@pytest.mark.parametrize("case,expected", [("clean", "match"), ("stale", "mismatch")])
@pytest.mark.parametrize("missing", [False, True])
def test_pilot_layout_keeps_submission_evidence(tmp_path, case, expected, missing):
    fixture = FIXTURES / case
    report = tmp_path / "report.html"
    sessions = [fixture / "lead.jsonl"]
    if not missing:
        sessions.append(fixture / "worker.jsonl")
    write_review(report, sessions=sessions, layout=fixture / "layout.json")
    data = payload(report)
    (result,) = data["versions"]["submissions"]
    (handoff,) = data["versions"]["handoffs"]
    assert result["submitted"][1] == (STALE_SHA if case == "stale" else CLEAN_SHA)
    assert [f["status"] for f in data["record"]["findings"]].count("failed") == (case == "stale")
    original = json.loads((fixture / "layout.json").read_text())
    assert data["index"]["handoffs"] == original["handoffs"]
    assert data["index"]["submissions"] == original["submissions"]
    if missing:
        assert result["status"] == "unknown"
        assert "worker-write-audit" in result["reason"]
        assert "worker trace is missing" in result["reason"]
        assert result["handoffs"] == [0]
        assert handoff["missing"] == ["sender"]
        assert handoff["status"] == "unknown"
        assert handoff["sender"] is None and handoff["receiver"][1] == CLEAN_SHA
    else:
        assert result["status"] == expected
        assert result["verdict"] == "passed"
        assert result["checked_digest"] == CLEAN_SHA
        assert result["check"] == observation_ref("worker", "worker-write-audit") + "/finding/0"
        assert handoff["status"] == "match"
        assert result.get("change") == (
            observation_ref("lead", "lead-edit") if case == "stale" else None
        )


@pytest.mark.parametrize("status", ["match", "mismatch", "unknown"])
def test_handoff_compares_captures_at_each_workspace_path(tmp_path, status):
    fixture = FIXTURES / "clean"
    data = json.loads((fixture / "layout.json").read_text())
    data["handoffs"][0].update(sender_path="splits.json", receiver_path="received/splits.json")
    layout = tmp_path / "layout.json"
    layout.write_text(json.dumps(data))
    lead = [json.loads(line) for line in (fixture / "lead.jsonl").read_text().splitlines()]
    receiver = next(record for record in lead if record["id"] == "lead-receive-fingerprint")
    receiver["data"]["version"].update(
        path="received/splits.json",
        sha256=STALE_SHA if status == "mismatch" else CLEAN_SHA,
    )
    worker = [json.loads(line) for line in (fixture / "worker.jsonl").read_text().splitlines()]
    if status == "unknown":
        # The sender event is present but the saved capture belongs to a different file.
        sender = next(
            record for record in worker if record.get("customType") == "kestrel.artifact/v1"
        )
        sender["data"]["version"]["path"] = "other.json"
    sessions = []
    for name, records in [("lead", lead), ("worker", worker)]:
        trace = tmp_path / f"{name}.jsonl"
        trace.write_text("".join(json.dumps(record) + "\n" for record in records))
        sessions.append(trace)
    report = tmp_path / "report.html"
    write_review(report, sessions=sessions, layout=layout)
    (handoff,) = payload(report)["versions"]["handoffs"]
    assert handoff["status"] == status
    assert handoff["missing"] == []
    assert handoff["receiver"][1] == (STALE_SHA if status == "mismatch" else CLEAN_SHA)
    assert (handoff["sender"] is None) == (status == "unknown")


@pytest.mark.parametrize("which", ["check", "handoff"])
@pytest.mark.parametrize("undeclared", [False, True])
def test_rejects_invalid_evidence_references(tmp_path, which, undeclared):
    fixture = FIXTURES / "clean"
    data = json.loads((fixture / "layout.json").read_text())
    entry = data["submissions"][0]["check"] if which == "check" else data["handoffs"][0]["sender"]
    entry["session_id" if undeclared else "observation_id"] = "typo"
    layout = tmp_path / "layout.json"
    layout.write_text(json.dumps(data))
    report = tmp_path / "report.html"
    with pytest.raises(ValueError, match="unavailable Pi observation"):
        write_review(
            report, sessions=[fixture / "lead.jsonl", fixture / "worker.jsonl"], layout=layout
        )
    assert not report.exists()


@pytest.mark.parametrize("identical", [False, True])
def test_change_attribution_requires_a_changed_capture_for_the_artifact(tmp_path, identical):
    stale, clean = FIXTURES / "stale", FIXTURES / "clean"
    records = [json.loads(line) for line in (stale / "lead.jsonl").read_text().splitlines()]
    by_id = {record.get("id"): record for record in records}
    records.remove(by_id["lead-edit-audit"])
    tool_result = by_id["lead-edit"]
    tool_result["parentId"] = "lead-edit-fingerprint"
    tool_call = by_id["lead-edit-assistant"]["message"]["content"][0]
    version = by_id["lead-edit-fingerprint"]["data"]["version"]
    if identical:
        clean_records = [
            json.loads(line) for line in (clean / "lead.jsonl").read_text().splitlines()
        ]
        records = records[: records.index(by_id["lead-submit-assistant"])]
        records.extend(
            record for record in clean_records if record.get("id", "").startswith("lead-submit")
        )
        next(record for record in records if record["id"] == "lead-submit-assistant")[
            "parentId"
        ] = "lead-edit"
        tool_call.update(
            name="write",
            arguments={"path": "splits.json", "content": (clean / "splits.json").read_text()},
        )
        tool_result["message"]["toolName"] = "write"
        version.update(operation="write", sha256=CLEAN_SHA)
    else:
        tool_call["arguments"]["path"] = "notes.txt"
        version["path"] = "notes.txt"
    trace = tmp_path / "lead.jsonl"
    trace.write_text("".join(json.dumps(record) + "\n" for record in records))
    report = tmp_path / "report.html"
    write_review(report, sessions=[trace, clean / "worker.jsonl"], layout=stale / "layout.json")
    (result,) = payload(report)["versions"]["submissions"]
    assert result["status"] == ("match" if identical else "mismatch")
    assert result.get("change") is None


@pytest.mark.parametrize(
    "changes,expected",
    [
        ({}, None),
        ({"confirmation": ["INV-104", "INV-105"]}, "Missing inventory IDs: INV-106"),
        (
            {"development": ["INV-101", "INV-102", "INV-101"]},
            "IDs assigned more than once: INV-101",
        ),
        ({"confirmation": ["INV-104", "INV-105", "INV-999"]}, "Unexpected IDs: INV-999"),
        (
            {
                "development": ["INV-101", "INV-102"],
                "confirmation": ["INV-103", "INV-104", "INV-105", "INV-106"],
            },
            "Confirmation has 4 IDs. Expected 3.",
        ),
    ],
)
def test_inventory_verifier_covers_disjoint_submissions(tmp_path, changes, expected):
    project_path = copyfile(EXAMPLE / "kestrel.verify.json", tmp_path / "kestrel.verify.json")
    copyfile(EXAMPLE / "inventory.csv", tmp_path / "inventory.csv")
    split = json.loads((EXAMPLE / "splits.json").read_text()) | changes
    assert set(split["development"]).isdisjoint(split["confirmation"])
    (tmp_path / "splits.json").write_text(json.dumps(split))
    project, _ = project_version(project_path)
    result = audit(project, tmp_path, registry=BUILTINS)
    (finding,) = result.findings
    assert set(finding.evidence) == {"inventory", "splits"}
    assert finding.status == ("failed" if expected else "passed")
    if expected:
        assert expected in finding.detail


@pytest.mark.parametrize("changed", [False, True])
def test_harness_bytes_bind_to_retained_check_without_layout(tmp_path, changed):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    project_path = copyfile(FIXTURES / "kestrel.verify.json", project_dir / "kestrel.verify.json")
    project, version = project_version(project_path)
    trace = copyfile(FIXTURES / "clean" / "worker.jsonl", tmp_path / "pi.jsonl")
    run = tmp_path / "run.json"
    now = datetime.now(UTC)
    run.write_text(
        Run(
            mode=Mode.EXPLORE,
            project_path=str(project_path),
            project=project,
            protocol=version,
            approval=None,
            started_at=now,
            ended_at=now,
            exit_code=0,
        ).model_dump_json()
    )
    delivered = copyfile(
        FIXTURES / ("stale" if changed else "clean") / "splits.json", tmp_path / "delivery"
    )
    receipt = tmp_path / "submission.json"
    runner = CliRunner()
    args = [
        "submit",
        str(receipt),
        "--run",
        str(run),
        "--artifact",
        "splits.json",
        "--delivered",
        str(delivered),
        "--check",
        "worker-write-audit",
        "--finding",
        "0",
    ]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    record = json.loads(receipt.read_text())
    assert record["sha256"] == hashlib.sha256(delivered.read_bytes()).hexdigest()
    assert runner.invoke(app, args, env={"KESTREL_AGENT_SESSION": "1"}).exit_code == 2
    assert runner.invoke(app, args).exit_code == 2
    report = tmp_path / "report.html"
    result = runner.invoke(
        app, ["review", str(report), "--run", str(run), "--submission", str(receipt)]
    )
    assert result.exit_code == 0, result.output
    data = payload(report)
    assert not data["index"]["submissions"]
    (comparison,) = data["versions"]["deliveries"]
    assert comparison["submitted"] == [None, record["sha256"]]
    assert comparison["checked_digest"] == CLEAN_SHA
    assert comparison["status"] == ("mismatch" if changed else "match")
    assert comparison["verdict"] == "passed"
    assert comparison.get("change") is None
    assert data["compliance"]["requirements"][0]["status"] == (
        "unresolved" if changed else "passed"
    )
    check = next(
        obs for obs in read_pi_session(trace).observations if obs.id == "worker-write-audit"
    )
    assert record["check_record_sha256"] == check.record.sha256
    with trace.open("r+") as stream:
        original = stream.read()
        stream.seek(0)
        stream.write(
            original.replace(
                '"id": "worker-write-audit"', '"id": "worker-write-audit", "changed": true'
            )
        )
        stream.truncate()
    with pytest.raises(ValueError, match="does not identify an available audit"):
        write_review(tmp_path / "modified.html", run=run, submissions=[receipt])


@pytest.mark.parametrize("changed", [False, True])
def test_harness_bytes_bind_to_saved_completion_finding(tmp_path, changed):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    for name in ["kestrel.verify.json", "inventory.csv", "splits.json"]:
        copyfile(EXAMPLE / name, workspace / name)
    manifest = workspace / "kestrel.verify.json"
    project, version = project_version(manifest)
    now = datetime.now(UTC)
    receipt = Run(
        mode=Mode.CONFIRM,
        project_path=str(manifest),
        project=project,
        protocol=version,
        approval=None,
        started_at=now,
        ended_at=now,
        exit_code=0,
        project_drift_at_exit=False,
    )
    receipt.confirmation_checks = finish_confirmation(receipt, manifest)
    assert receipt.confirmation_checks.status == "complete"
    run = tmp_path / "run.json"
    run.write_text(receipt.model_dump_json())
    digest = hashlib.sha256(run.read_bytes()).hexdigest()
    delivered = tmp_path / "delivered.json"
    checked_bytes = (workspace / "splits.json").read_bytes()
    delivered.write_bytes(checked_bytes + (b"\n" if changed else b""))
    submission = tmp_path / "submission.json"
    runner = CliRunner()
    args = [
        "submit",
        str(submission),
        "--run",
        str(run),
        "--artifact",
        "splits.json",
        "--delivered",
        str(delivered),
    ]
    result = runner.invoke(app, [*args, "--completion", "0" * 64, "--finding", "0"])
    assert result.exit_code == 2 and "does not identify the supplied run" in result.output
    result = runner.invoke(app, [*args, "--completion", digest, "--finding", "1"])
    assert result.exit_code == 2 and "designated finding is unavailable" in result.output
    result = runner.invoke(app, [*args, "--completion", digest, "--finding", "0"])
    assert result.exit_code == 0, result.output
    assert ("differs from checked version" in result.output) == changed
    assert json.loads(submission.read_text())["check"] == {
        "source": "completion",
        "finding_index": 0,
    }

    report = tmp_path / "report.html"
    write_review(report, run=run, submissions=[submission])
    data = payload(report)
    assert data["run"]["exit_code"] == 0
    assert data["run"]["confirmation_checks"]["status"] == "complete"
    (comparison,) = data["versions"]["deliveries"]
    assert comparison["check"] == "completion/finding/0"
    assert comparison["verdict"] == "passed"
    assert comparison["checked_digest"] == hashlib.sha256(checked_bytes).hexdigest()
    assert comparison["status"] == ("mismatch" if changed else "match")
    assert data["compliance"]["passed"] == (0 if changed else 1)

    receipt.confirmation_checks.audit.protocol_sha256 = "0" * 64
    run.write_text(receipt.model_dump_json())
    new_digest = hashlib.sha256(run.read_bytes()).hexdigest()
    result = runner.invoke(app, [*args, "--completion", new_digest, "--finding", "0"])
    assert result.exit_code == 2 and "used a different protocol" in result.output
    with pytest.raises(ValueError, match="does not identify the supplied run"):
        write_review(tmp_path / "changed-run.html", run=run, submissions=[submission])


@pytest.mark.parametrize(
    "status,assessment,gate,summary",
    [
        ("passed", "determined", "complete", "passed"),
        ("not_applicable", "determined", "complete", "not_applicable"),
        ("failed", "determined", "incomplete", "failed"),
        ("unverified", "missing_evidence", "incomplete", "unresolved"),
        ("unverified", "inconclusive", "incomplete", "unresolved"),
        ("unverified", "unspecified", "incomplete", "unresolved"),
        ("pending", "outstanding", "incomplete", "unresolved"),
        ("requires_review", "human_review", "incomplete", "unresolved"),
        ("error", "technical_error", "incomplete", "unresolved"),
    ],
)
def test_required_outcomes_with_bound_delivery(tmp_path, status, assessment, gate, summary):
    manifest = EXAMPLE / "kestrel.verify.json"
    project, version = project_version(manifest)
    now = datetime.now(UTC)
    report = audit(project, EXAMPLE, BUILTINS).model_dump()
    item = report["findings"][0]
    item["status"] = status
    item["outcome"] = {
        "verdict": {"passed": "meets", "failed": "violates", "not_applicable": "inapplicable"}.get(
            status, "undetermined"
        ),
        "assessment": assessment,
    }
    checks = confirmation_checks(Audit.model_validate(report))
    assert checks.status == gate
    run = Run(
        mode=Mode.CONFIRM,
        project_path=str(manifest),
        project=project,
        protocol=version,
        approval=Approval(
            project_path=str(manifest),
            protocol=version,
            approved_by="test reviewer",
            approved_at=now,
        ),
        started_at=now,
        ended_at=now,
        exit_code=0,
        project_drift_at_exit=False,
        confirmation_checks=checks,
    )
    source = tmp_path / "run.json"
    source_bytes = run.model_dump_json().encode()
    source.write_bytes(source_bytes)
    reviewed_digest = hashlib.sha256(source_bytes).hexdigest()
    revised = tmp_path / "reviewed.json"
    runner = CliRunner()
    args = [
        "disposition",
        str(revised),
        "--run",
        str(source),
        "--reviewed-digest",
        reviewed_digest,
        "--finding",
        "0",
        "--by",
        "test reviewer",
        "--decision",
        "accepted",
        "--impact",
        "Test impact",
        "--rationale",
        "Test rationale",
        "--amendment-version",
        str(version.version + 1),
        "--amendment-change",
        "Test amendment",
    ]
    result = runner.invoke(app, args)
    assert source.read_bytes() == source_bytes
    if status == "failed":
        assert result.exit_code == 0, result.output
        assert runner.invoke(app, args).exit_code == 2
        reviewed = Run.model_validate_json(revised.read_bytes())
        assert reviewed.confirmation_checks.status == "complete"
        assert reviewed.confirmation_checks.audit.protocol_version == version.version
        original = run.confirmation_checks.audit.findings[0]
        decided = reviewed.confirmation_checks.audit.findings[0]
        assert original.model_dump(exclude={"disposition"}) == decided.model_dump(
            exclude={"disposition"}
        )
        assert decided.disposition.source_run_sha256 == reviewed_digest
        source = revised
    else:
        assert result.exit_code == 2 and not revised.exists()

    delivered = tmp_path / "delivered.json"
    copyfile(EXAMPLE / "splits.json", delivered)
    submission = tmp_path / "submission.json"
    result = runner.invoke(
        app,
        [
            "submit",
            str(submission),
            "--run",
            str(source),
            "--completion",
            hashlib.sha256(source.read_bytes()).hexdigest(),
            "--finding",
            "0",
            "--artifact",
            "splits.json",
            "--delivered",
            str(delivered),
        ],
    )
    assert result.exit_code == 0, result.output
    html = tmp_path / "review.html"
    write_review(html, run=source, submissions=[submission])
    compliance = payload(html)["compliance"]
    (row,) = compliance["requirements"]
    assert row["status"] == summary
    assert compliance["passed"] == (status == "passed")
    assert compliance["applicable"] == (status != "not_applicable")
    assert compliance["unresolved"] == (summary == "unresolved")
    assert compliance["accepted_deviations"] == (status == "failed")
    if summary == "unresolved":
        assert assessment in row["reasons"]


def test_native_claude_trajectory_links_delivered_advice_and_comparable_recheck(
    tmp_path,
):
    from kestrel.integrations.command_hooks import feedback_hook

    project = tmp_path / "kestrel.verify.json"
    project.write_text(
        json.dumps(
            {
                "schema_version": "kestrel.verification_project/v1",
                "objective": "Retain the intended literal source text.",
                "protocol": {
                    "id": "quote",
                    "version": 1,
                    "requirements": [
                        {
                            "id": "quotation",
                            "applies_to": "quote",
                            "level": "required",
                            "obligation": "The quotation occurs in the source.",
                            "verifier": "exact_quote/v1",
                        }
                    ],
                },
                "subjects": [
                    {
                        "id": "quote",
                        "kind": "quote",
                        "evidence": {
                            "citation": "citation.json",
                            "source": "source.txt",
                        },
                    }
                ],
            }
        )
    )
    citation = tmp_path / "citation.json"
    (tmp_path / "source.txt").write_text("A verified excerpt.")
    log = tmp_path / "session.jsonl"

    def entry(kind, **extra):
        return {
            "type": kind,
            "isSidechain": False,
            "sessionId": "test-session",
            "timestamp": "2026-12-17T17:00:00Z",
            **extra,
        }

    def write_records(call, text, advisory=False):
        citation.write_text(json.dumps({"quote": text}))
        raw = json.dumps(
            {
                "session_id": "test-session",
                "hook_event_name": "PostToolUse",
                "cwd": str(tmp_path),
                "tool_name": "Write",
                "tool_use_id": call,
                "tool_input": {"file_path": str(citation)},
            }
        ).encode()
        obs, reply = feedback_hook(raw, project, harness="claude-code", advisory=advisory)
        reply["kestrel.audit/v1"] = obs.audit.model_dump(mode="json")
        rows = [
            entry(
                "assistant",
                uuid=f"call-{call}",
                message={
                    "id": call,
                    "content": [{"type": "tool_use", "id": call, "name": "Write"}],
                },
            ),
            entry(
                "user",
                uuid=f"result-{call}",
                message={
                    "content": [{"type": "tool_result", "tool_use_id": call, "is_error": False}]
                },
            ),
            entry(
                "attachment",
                attachment={
                    "type": "hook_success",
                    "hookEvent": "PostToolUse",
                    "toolUseID": call,
                    "exitCode": 0,
                    "stdout": json.dumps(reply),
                },
            ),
        ]
        return rows, reply.get("hookSpecificOutput", {}).get("additionalContext")

    before, message = write_records("before", "different text", advisory=True)
    after, _ = write_records("after", "A verified excerpt.")
    unrelated = entry(
        "attachment",
        attachment={
            "type": "hook_additional_context",
            "hookEvent": "PostToolUse",
            "toolUseID": "before",
            "content": ["Kestrel verification (advisory):\nUNRELATED PRIVATE HOOK TEXT"],
        },
    )
    delivery = entry(
        "attachment",
        attachment={
            "type": "hook_additional_context",
            "hookEvent": "PostToolUse",
            "toolUseID": "before",
            "content": [message],
        },
    )

    report = tmp_path / "review.html"
    startup = entry("attachment", attachment={
        "type": "hook_success", "hookEvent": "SessionStart", "exitCode": 0,
        "stdout": json.dumps({"kestrel.protocol_start/v1": "draft_requested"}),
    })
    rows = [startup, *before, unrelated, delivery, *after]
    log.write_text("".join(json.dumps(item) + "\n" for item in rows))
    result = CliRunner().invoke(app, ["review", str(report), "--claude-session", str(log)])
    assert result.exit_code == 0, result.output
    data = payload(report)
    assert data["index"]["stages"] == [{"name": "Claude Code", "sessions": ["test-session"]}]
    assert data["record"]["sources"][0]["source_format"] == "claude_jsonl/v1"
    assert "source_path" not in data["record"]["sources"][0]
    assert not data["raw"]
    assert data["record"]["observations"][0]["kind"] == "protocol_draft_requested"
    checks = [obs for obs in data["record"]["observations"] if obs.get("audit")]
    assert [obs["audit"]["findings"][0]["status"] for obs in checks] == ["failed", "passed"]
    spans = [finding.get("spans") for finding in data["record"]["findings"]]
    assert spans == [None, [{"role": "source", "start": 0, "end": 19, "line": 1}]]
    assert checks[0]["advisory"]["message"] == message and "advisory" not in checks[1]
    assert "UNRELATED PRIVATE HOOK TEXT" not in report.read_text()

    log.write_text("".join(json.dumps(item) + "\n" for item in [*before, unrelated, *after]))
    report.unlink()
    write_review(report, claude_sessions=[log])
    assert not any(obs.get("advisory") for obs in payload(report)["record"]["observations"])


def test_experiment_export_keeps_unavailable_runs_and_scoring_separate(tmp_path):
    from kestrel.reports.experiment import ExpectedCheck, Experiment, ExperimentRun

    experiment = Experiment(
        title="Synthetic comparison",
        runs=[
            ExperimentRun(
                id="sample--claude--advisory--1",
                scenario="Sample",
                agent="Claude Code",
                arm="advisory",
                status="unfinished",
                final_check="unavailable",
                trace_issue="Native trace unavailable or unreadable.",
                expected_checks=[ExpectedCheck(subject="result", requirement="verify-result")],
            )
        ],
    )
    report = tmp_path / "experiment.html"
    write_review(report, experiment=experiment)
    data = payload(report)
    assert data["index"]["stages"] == []
    (run,) = data["experiment"]["runs"]
    assert run["final_check"] == "unavailable"
    assert run["scientific_acceptance"] == "pending"
    assert run["expected_checks"][0]["minimum_events"] == 1
    assert run["cost"] is None

    experiment.runs[0].session = "unknown"
    with pytest.raises(ValueError, match="unavailable native session"):
        write_review(tmp_path / "invalid.html", experiment=experiment)


def test_coverage_marks_disposition_evidence_and_goes_stale(tmp_path):
    manifest = EXAMPLE / "kestrel.verify.json"
    project, version = project_version(manifest)
    now = datetime.now(UTC)
    report = audit(project, EXAMPLE, BUILTINS).model_dump()
    item = report["findings"][0]
    item.update(status="failed", outcome={"verdict": "violates", "assessment": "determined"})
    item["disposition"] = {
        "impact": "Test impact",
        "rationale": "Test rationale",
        "decision": "accepted",
        "reviewer": "test reviewer",
        "decided_at": now.isoformat(),
        "source_run_sha256": "0" * 64,
    }
    run = tmp_path / "run.json"
    run.write_text(
        Run(
            mode=Mode.CONFIRM,
            project_path=str(manifest),
            project=project,
            protocol=version,
            approval=None,
            started_at=now,
            ended_at=now,
            exit_code=0,
            project_drift_at_exit=False,
            confirmation_checks=confirmation_checks(Audit.model_validate(report)),
        ).model_dump_json()
    )
    current = {
        role: (ev["path"], ev["sha256"]) for role, ev in item["evidence"].items() if ev["sha256"]
    }
    assert len(current) == 2
    (first, (_, sha)), (second, _) = current.items()

    def review(name, viewed):
        coverage = tmp_path / f"{name}.json"
        coverage.write_text(
            json.dumps({"schema_version": "kestrel.review_coverage/v1", "viewed": viewed})
        )
        out = tmp_path / f"{name}.html"
        result = CliRunner().invoke(
            app, ["review", str(out), "--run", str(run), "--coverage", str(coverage)]
        )
        return result, out

    def mark(role, digest, finding="completion/finding/0"):
        return {"finding": finding, "role": role, "path": current[role][0], "sha256": digest}

    cases = {
        "none": ([], "not_viewed", {first: "not_viewed", second: "not_viewed"}),
        "partial": ([mark(first, sha)], "not_viewed", {first: "viewed", second: "not_viewed"}),
        "all": (
            [mark(role, digest) for role, (_, digest) in current.items()],
            "viewed",
            {first: "viewed", second: "viewed"},
        ),
        # The evidence changed after the reviewer opened it.
        "stale": (
            [mark(first, "f" * 64), mark(second, current[second][1])],
            "stale",
            {first: "stale", second: "viewed"},
        ),
        # A mark on another finding does not cover this one.
        "other": ([mark(first, sha, finding="other/finding/0")], "not_viewed", None),
    }
    for name, (viewed, status, roles) in cases.items():
        result, out = review(name, viewed)
        assert result.exit_code == 0, result.output
        data = payload(out)
        views = data["coverage"]["dispositions"]["completion/finding/0"]
        assert views["status"] == status, name
        if roles:
            assert views["evidence"] == roles
        assert data["coverage"]["viewed"] == viewed

    report_without = tmp_path / "plain.html"
    write_review(report_without, run=run)
    assert payload(report_without)["coverage"] is None

    bad = [
        {"schema_version": "kestrel.review_coverage/v2", "viewed": []},
        {"schema_version": "kestrel.review_coverage/v1"},
        {"schema_version": "kestrel.review_coverage/v1", "viewed": [mark(first, "abc")]},
        {"schema_version": "kestrel.review_coverage/v1", "viewed": [{**mark(first, sha), "x": 1}]},
    ]
    for i, document in enumerate(bad):
        coverage = tmp_path / f"bad{i}.json"
        coverage.write_text(json.dumps(document))
        out = tmp_path / f"bad{i}.html"
        result = CliRunner().invoke(
            app, ["review", str(out), "--run", str(run), "--coverage", str(coverage)]
        )
        assert result.exit_code == 2 and "kestrel.review_coverage/v1" in result.output
        assert not out.exists()
    (tmp_path / "bad.json").write_text("{not json")
    out = tmp_path / "unparsed.html"
    args = ["review", str(out), "--run", str(run), "--coverage", str(tmp_path / "bad.json")]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 2 and "kestrel.review_coverage/v1" in result.output


def test_fellows_model_telemetry_preserves_source_and_unknowns(tmp_path):
    """Synthetic telemetry for the paired-window handoff, independent of scientific scoring."""
    from tests.test_claude_session import row
    from tests.test_codex_session import HEADER, record, response

    pi = tmp_path / "pi.jsonl"
    pi.write_text("".join(json.dumps(entry) + "\n" for entry in [
        {"type": "session", "id": "paired-window", "version": 3},
        {"type": "model_change", "id": "first", "provider": "fixture", "modelId": "selected"},
        {"type": "model_change", "id": "other", "provider": "fixture", "modelId": "other-branch"},
        {"type": "message", "id": "answer", "parentId": "first", "message": {
            "role": "assistant", "provider": "fixture", "model": "reported", "stopReason": "length",
        }},
    ]))
    pi_report = tmp_path / "pi-review.html"
    write_review(pi_report, sessions=[pi])
    telemetry = payload(pi_report)["record"]["observations"][-1]["model_telemetry"]
    assert telemetry["requested_model"] == "selected" and telemetry["request_record"]["line"] == 2
    assert telemetry["reported_model"] == "reported" and telemetry["truncated"] is True
    assert telemetry["fallback_model"] is telemetry["explicit_refusal"] is None

    codex = tmp_path / "codex.jsonl"
    codex.write_bytes(
        HEADER
        + record("turn_context", model="requested", turn_id="turn")
        + record("event_msg", type="model_reroute", from_model="requested", to_model="fallback")
        + response(None, model="reported")
        + response(None, turn_id="another", response_id="no-telemetry")
    )
    claude = tmp_path / "claude.jsonl"
    claude.write_bytes(
        row("a", [], session="paired-window-claude",
            message={"model": "fixture", "usage": {"output_tokens": 1}})
        + row("b", [], session="paired-window-claude",
              message={"model": "fixture", "stop_reason": "refusal"})
    )
    desktop_report = tmp_path / "desktop-review.html"
    write_review(desktop_report, codex_sessions=[codex], claude_sessions=[claude])
    observed = payload(desktop_report)["record"]["observations"]
    refusal = next(item["model_telemetry"] for item in observed
                   if item["model_telemetry"]["explicit_refusal"])
    assert refusal["explicit_refusal"] == "refusal" and refusal["signal_record"]["line"] == 2
    fallback = next(item["model_telemetry"] for item in observed if item["kind"] == "model_reroute")
    assert fallback["fallback_model"] == "fallback" and fallback["reported_model"] is None
    reported = next(item["model_telemetry"] for item in observed
                    if item["model_telemetry"]["reported_model"] == "reported")
    assert reported["requested_model"] == "requested" and reported["fallback_model"] is None
    missing = next(item["model_telemetry"] for item in observed if "no-telemetry" in item["id"])
    assert all(value is None for value in missing.values())
