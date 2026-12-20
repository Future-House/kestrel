"""Exercise the scoped policy through the usual submit and review commands."""

import hashlib
import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path
from shutil import copyfile

import pytest
from typer.testing import CliRunner

from kestrel.integrations import magpie
from kestrel.models.scoped_evidence import ScopedAssessment
from kestrel.verification import Project
from kestrel.verification.run import Approval, Mode, Run, app, finish_confirmation, project_version
from kestrel.verification.scoped_gate import request_digest

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/biology_revision"


def prepare(tmp_path, monkeypatch, snapshot, claim, value, *, offset=0):
    monkeypatch.syspath_prepend(str(EXAMPLE))
    from receipt import load, stage_handoff

    path = stage_handoff(
        tmp_path / "study",
        load("dossier.json"),
        load("review.json"),
        snapshot,
        claim,
        value,
    )
    if offset:
        plan = Project.model_validate_json(path.read_bytes())
        plan.scoped_handoff.evidence[0].start = offset
        path.write_text(plan.model_dump_json())
    project, version = project_version(path)
    now = datetime.now(UTC)
    run = Run(
        mode=Mode.CONFIRM,
        project_path=str(path),
        project=project,
        protocol=version,
        approval=Approval(
            project_path=str(path),
            protocol=version,
            approved_by="fixture reviewer",
            approved_at=now,
        ),
        started_at=now,
        ended_at=now,
        exit_code=0,
        project_drift_at_exit=False,
    )
    run.confirmation_checks = finish_confirmation(run, path)
    assert run.confirmation_checks.status == "complete"
    run_path = tmp_path / "run.json"
    run_path.write_text(run.model_dump_json())
    delivered = copyfile(path.parent / "proposal.json", tmp_path / "delivered.json")
    out = tmp_path / "submission.json"
    finding = next(
        i
        for i, row in enumerate(run.confirmation_checks.audit.findings)
        if row.requirement.id == "proposal-structure"
    )
    args = [
        "submit",
        str(out),
        "--run",
        str(run_path),
        "--artifact",
        "proposal.json",
        "--delivered",
        str(delivered),
        "--finding",
        str(finding),
        "--completion",
        hashlib.sha256(run_path.read_bytes()).hexdigest(),
    ]
    return path, run_path, delivered, out, args


def support(request):
    return ScopedAssessment(
        request_sha256=request_digest(request),
        engine="fixture/v1",
        snapshot_fingerprint="fixture",
        status="supported",
        reason="fixture_supported",
        supporting_groups={"original_tray": ["paper_v1"]},
        conflicting_groups={},
        excluded=["height_v1"],
    )


@pytest.mark.parametrize(
    "snapshot,claim,value,expected,supporting,conflicting,reason",
    [
        ("original", "tray_leaves", "higher", "accepted", 1, 0, "applicable_supporting_evidence"),
        ("corrected", "tray_leaves", "lower", "accepted", 1, 0, "applicable_supporting_evidence"),
        (
            "corrected",
            "tray_leaves",
            "higher",
            "review_required",
            0,
            1,
            "applicable_conflicting_evidence",
        ),
        ("duplicate", "tray_leaves", "lower", "accepted", 1, 0, "applicable_supporting_evidence"),
        (
            "conflict",
            "tray_leaves",
            "lower",
            "review_required",
            1,
            1,
            "applicable_conflicting_evidence",
        ),
        ("conflict", "tray_height", "lower", "accepted", 1, 0, "applicable_supporting_evidence"),
        (
            "conflict",
            "field_leaves",
            "lower",
            "review_required",
            0,
            0,
            "only_out_of_scope_evidence",
        ),
    ],
)
def test_real_magpie_handoff(
    tmp_path, monkeypatch, snapshot, claim, value, expected, supporting, conflicting, reason
):
    if importlib.util.find_spec("magpie") is None:
        pytest.skip("optional Magpie checkout unavailable")
    pytest.importorskip("magpie.tools")
    from magpie import tools

    if not hasattr(tools, "tool_assess_evidence"):
        pytest.skip("Magpie scoped assessment v1 unavailable")
    _, run, _, out, args = prepare(tmp_path, monkeypatch, snapshot, claim, value)
    result = CliRunner().invoke(app, args)
    assert result.exit_code == (0 if expected == "accepted" else 1), result.output
    decision = json.loads(out.read_text())["scoped_decision"]
    assert decision["reason"] == reason
    assert decision["disposition"] == expected
    assessment = decision["assessment"]
    assert len(assessment["supporting_groups"]) == supporting
    assert len(assessment["conflicting_groups"]) == conflicting
    assert set(row["status"] for row in decision["audit"]["findings"]) == {"passed"}
    if snapshot == "duplicate":
        assert assessment["supporting_groups"] == {"original_tray": ["mirror_v1", "paper_v2"]}

    report = tmp_path / "review.html"
    result = CliRunner().invoke(
        app, ["review", str(report), "--run", str(run), "--submission", str(out)]
    )
    assert result.exit_code == 0, result.output
    html = report.read_text()
    data = json.loads(
        html.split('<script id="payload" type="application/json">', 1)[1].split("</script>", 1)[0]
    )
    assert data["deliveries"][0]["scoped_decision"] == decision
    structure = next(
        x for x in data["compliance"]["requirements"] if x["requirement"] == "proposal-structure"
    )
    assert structure["status"] == ("passed" if expected == "accepted" else "unresolved")


@pytest.mark.parametrize(
    "problem", ["artifact", "missing", "anchor", "unavailable", "stale", "race"]
)
def test_scoped_failure_cannot_advance(tmp_path, monkeypatch, problem):
    project, _, delivered, out, args = prepare(
        tmp_path, monkeypatch, "original", "tray_leaves", "higher"
    )
    if problem == "artifact":
        delivered.write_bytes(delivered.read_bytes() + b" ")
    if problem == "missing":
        (project.parent / "paper_v1.txt").unlink()
    if problem == "anchor":
        (project.parent / "paper_v1.txt").write_text("Different text.")

    def assess(request):
        if problem == "unavailable":
            raise ModuleNotFoundError("magpie")
        if problem == "stale":
            return support(request).model_copy(update={"request_sha256": "sha256:" + "0" * 64})
        if problem == "race":
            delivered.write_bytes(delivered.read_bytes() + b" ")
            return support(request)
        pytest.fail("unverified bytes must not be passed to Magpie")

    monkeypatch.setattr(magpie, "assess", assess)
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 1, result.output
    original = out.read_bytes()
    assert json.loads(original)["scoped_decision"]["disposition"] == (
        "review_required" if problem in ("missing", "anchor") else "failed"
    )
    assert CliRunner().invoke(app, args).exit_code == 2
    assert out.read_bytes() == original


def test_interrupted_assessment_can_retry(tmp_path, monkeypatch):
    _, _, _, out, args = prepare(tmp_path, monkeypatch, "original", "tray_leaves", "higher")

    def interrupted(_request):
        raise KeyboardInterrupt

    monkeypatch.setattr(magpie, "assess", interrupted)
    assert CliRunner().invoke(app, args).exit_code != 0
    assert not out.exists()
    monkeypatch.setattr(magpie, "assess", support)
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert json.loads(out.read_text())["scoped_decision"]["disposition"] == "accepted"


def test_replayed_magpie_result_for_same_claim_cannot_advance(tmp_path, monkeypatch):
    if importlib.util.find_spec("magpie") is None:
        pytest.skip("optional Magpie checkout unavailable")
    import magpie as upstream

    if not hasattr(upstream, "tool_assess_evidence"):
        pytest.skip("Magpie scoped assessment v1 unavailable")
    tool = upstream.tool_assess_evidence
    project, run_path, delivered, out, args = prepare(
        tmp_path, monkeypatch, "original", "tray_leaves", "higher"
    )
    captured = None

    def record(**kwargs):
        nonlocal captured
        captured = tool(**kwargs)
        return captured

    monkeypatch.setattr(upstream, "tool_assess_evidence", record)
    assert CliRunner().invoke(app, args).exit_code == 0
    assert captured is not None

    # Same claim and sources, but a subsequent proposal was checked with different bytes.
    delivered.write_bytes(delivered.read_bytes() + b" ")
    copyfile(delivered, project.parent / "proposal.json")
    run = Run.model_validate_json(run_path.read_bytes())
    run.confirmation_checks = finish_confirmation(run, project)
    revised = run.model_dump_json().encode()
    run_path.write_bytes(revised)
    args[1] = str(tmp_path / "retry.json")
    args[-1] = hashlib.sha256(revised).hexdigest()
    monkeypatch.setattr(upstream, "tool_assess_evidence", lambda **_: captured)
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 1, result.output
    decision = json.loads(Path(args[1]).read_bytes())["scoped_decision"]
    assert decision["disposition"] == "failed"
    assert "different snapshot" in decision["reason"]
    assert json.loads(out.read_bytes())["scoped_decision"]["disposition"] == "accepted"


def test_wrong_quote_offset_blocks_even_with_matching_source_version(tmp_path, monkeypatch):
    _, _, _, out, args = prepare(
        tmp_path, monkeypatch, "original", "tray_leaves", "higher", offset=1
    )

    def unexpected(_request):
        pytest.fail("unverified anchors must not be passed to Magpie")

    monkeypatch.setattr(magpie, "assess", unexpected)
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 1, result.output
    decision = json.loads(out.read_bytes())["scoped_decision"]
    assert decision["disposition"] == "review_required"
    finding = decision["audit"]["findings"][0]
    assert finding["status"] == "failed"
    assert "byte range" in finding["detail"]
    assert (
        finding["evidence"]["source"]["sha256"]
        == (decision["request"]["evidence"][0]["source"]["sha256"][7:])
    )
