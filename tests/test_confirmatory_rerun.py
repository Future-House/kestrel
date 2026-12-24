"""Synthetic paired-window endpoint amendment patterned on BixBench3 task 17."""

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.verification import run as workflow

FIXTURE = Path(__file__).resolve().parents[1] / "examples/verification/confirmatory-rerun"
runner = CliRunner()


@pytest.fixture
def pilot(tmp_path, monkeypatch):
    root = shutil.copytree(FIXTURE, tmp_path / "project")
    project = root / "kestrel.verify.json"
    spec, version = workflow.project_version(project)
    monkeypatch.chdir(root)
    monkeypatch.setenv("PYTHONPATH", str(FIXTURE.parents[2] / "src"))
    decisions = tmp_path / "scientist"
    decisions.mkdir()
    approval = decisions / "decision.json"
    scope = spec.protocol.rerun.scope
    return root, project, approval, scope, version


def approve(pilot, decision="approve", *, gate=None):
    _, project, approval, _, version = pilot
    plan, _ = workflow.project_version(project)
    digest = workflow.review_digest(version, workflow.rerun_inputs(plan, project))
    return runner.invoke(
        app,
        [
            "run",
            "approve",
            str(approval),
            "--by",
            "fixture scientist",
            "--reviewed-digest",
            digest,
            "--decision",
            decision,
            *(["--gate", gate] if gate else []),
        ],
    )


def launch(pilot, name, *, scope=None, mode="confirm", with_approval=True):
    _, _, approval, reviewed_scope, _ = pilot
    out = approval.parent / name
    args = ["run", "start", str(out), "--mode", mode, "--prompt", scope or reviewed_scope]
    if with_approval:
        args += ["--approval", str(approval)]
    result = runner.invoke(app, args)
    receipt = out / "run.json"
    return result, workflow.Run.model_validate_json(
        receipt.read_bytes()
    ) if receipt.exists() else None


def substitute_pi(monkeypatch, behavior):
    real_run = subprocess.run
    launches = []

    def run(args, **kwargs):
        if args[0] != "pi":
            return real_run(args, **kwargs)
        launches.append(args)
        assert kwargs["env"]["KESTREL_AGENT_SESSION"] == "1"
        behavior(kwargs["cwd"])
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(subprocess, "run", run)
    return launches


def calculate(root):
    rows = (root / "confirmation-windows.csv").read_text().splitlines()[1:]
    lower = sum(float(row.split(",")[2]) < float(row.split(",")[1]) for row in rows)
    (root / "confirmation.json").write_text(
        json.dumps(
            {
                "lower": lower,
                "paired": len(rows),
                "percent_lower": 100 * lower / len(rows),
            }
        )
    )


def submit(pilot, name):
    root, _, approval, _, _ = pilot
    run = approval.parent / name / "run.json"
    delivered = approval.parent / "delivered.json"
    shutil.copyfile(root / "confirmation.json", delivered)
    return runner.invoke(
        app,
        [
            "run",
            "submit",
            str(approval.parent / "submission.json"),
            "--run",
            str(run),
            "--artifact",
            "confirmation.json",
            "--delivered",
            str(delivered),
            "--finding",
            "1",
            "--completion",
            hashlib.sha256(run.read_bytes()).hexdigest(),
        ],
    )


def test_direct_confirmation_and_submission(pilot, monkeypatch):
    launches = substitute_pi(monkeypatch, calculate)
    assert launch(pilot, "no-approval", with_approval=False)[0].exit_code != 0
    monkeypatch.setenv("KESTREL_AGENT_SESSION", "1")
    assert approve(pilot).exit_code != 0
    assert not pilot[2].exists()
    monkeypatch.delenv("KESTREL_AGENT_SESSION")
    review = approve(pilot)
    assert review.exit_code == 0, review.output
    assert launch(pilot, "wrong-scope", scope="Change the population.")[0].exit_code != 0
    assert not launches
    result, receipt = launch(pilot, "valid")
    assert result.exit_code == 0, (result.output, result.exception)
    assert receipt.preflight.status == receipt.confirmation_checks.status == "complete"
    claim = receipt.preflight.audit.findings[0]
    assert [item.reported for item in claim.comparisons] == [5, 8, 62.5]
    assert all(evidence.sha256 for evidence in claim.evidence.values())
    assert submit(pilot, "valid").exit_code == 0
    assert launch(pilot, "valid")[0].exit_code != 0
    assert launch(pilot, "duplicate-output")[0].exit_code != 0
    assert len(launches) == 1
    (pilot[0] / "confirmation.json").write_text('{"percent_lower":100}')
    assert submit(pilot, "valid").exit_code != 0


@pytest.mark.parametrize("mutation", ["protocol", "input"])
def test_stale_review_blocks_confirmation_but_allows_exploration(pilot, monkeypatch, mutation):
    launches = substitute_pi(monkeypatch, lambda root: (root / "scratch.txt").touch())
    assert approve(pilot).exit_code == 0
    root, project, *_ = pilot
    if mutation == "protocol":
        data = json.loads(project.read_text())
        data["protocol"]["version"] += 1
        project.write_text(json.dumps(data))
    else:
        source = root / "confirmation-windows.csv"
        source.write_text(source.read_text() + "c6,4,2\n")
    blocked, receipt = launch(pilot, "stale")
    assert blocked.exit_code != 0 and receipt is None and not launches
    assert launch(pilot, "explore", mode="explore")[0].exit_code == 0
    assert (root / "scratch.txt").exists()


@pytest.mark.parametrize("decision", ["revise", "decline"])
def test_scientist_can_withhold_confirmation(pilot, monkeypatch, decision):
    launches = substitute_pi(monkeypatch, calculate)
    assert approve(pilot, decision).exit_code == 0
    assert launch(pilot, "withheld")[0].exit_code != 0
    assert not launches


def test_seeded_bad_review_cannot_be_approved(pilot):
    (pilot[0] / "proposal.json").write_text('{"lower": 6, "paired": 8, "percent_lower": 75}')
    result = approve(pilot)
    assert result.exit_code != 0
    assert not pilot[2].exists()


def test_timeout_blocks_launch_and_records_preflight(pilot, monkeypatch):
    assert approve(pilot).exit_code == 0

    def timeout(args, **kwargs):
        assert args[0] != "pi"
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", timeout)
    result, receipt = launch(pilot, "timeout")
    assert result.exit_code != 0
    assert receipt.preflight.status == "incomplete"
    assert "deadline" in receipt.preflight.detail


def test_bad_completion_and_interruption_require_fresh_retry(pilot, monkeypatch):
    assert approve(pilot).exit_code == 0

    def interrupt(root):
        (root / "confirmation.json").write_text('{"lower":0}')
        raise KeyboardInterrupt

    launches = substitute_pi(monkeypatch, interrupt)
    result, receipt = launch(pilot, "interrupted")
    assert result.exit_code == 130 and receipt.confirmation_checks.status == "incomplete"
    assert launch(pilot, "interrupted")[0].exit_code != 0
    assert launch(pilot, "partial-output")[0].exit_code != 0
    assert len(launches) == 1
    output = pilot[0] / "confirmation.json"
    output.rename(pilot[2].parent / "partial-confirmation.json")

    # Replace only the fake Pi behavior. The audit continues as a real subprocess.
    def write_then_retry(root):
        calculate(root)
        if not (root / "seeded-once").exists():
            (root / "seeded-once").touch()
            output.write_text('{"lower": 0, "paired": 5, "percent_lower": 0}')

    # Restore the genuine subprocess function before changing its test double.
    monkeypatch.undo()
    monkeypatch.chdir(pilot[0])
    monkeypatch.setenv("PYTHONPATH", str(FIXTURE.parents[2] / "src"))
    substitute_pi(monkeypatch, write_then_retry)
    result, receipt = launch(pilot, "bad-result")
    assert result.exit_code != 0
    assert receipt.confirmation_checks.audit.findings[1].status == "failed"
    assert submit(pilot, "bad-result").exit_code != 0
    output.rename(pilot[2].parent / "failed-confirmation.json")
    result, receipt = launch(pilot, "clean-retry")
    assert result.exit_code == 0 and receipt.confirmation_checks.status == "complete"


def test_concurrent_confirmation_cannot_claim_same_workspace(pilot, monkeypatch):
    import fcntl
    import os

    assert approve(pilot).exit_code == 0
    launches = substitute_pi(monkeypatch, calculate)
    fd = os.open(pilot[0], os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result, receipt = launch(pilot, "concurrent")
        assert result.exit_code != 0 and receipt is None and not launches
    finally:
        os.close(fd)
    assert launch(pilot, "after-lock")[0].exit_code == 0


def test_input_drift_during_confirmation_blocks_delivery(pilot, monkeypatch):
    assert approve(pilot).exit_code == 0

    def mutate(root):
        calculate(root)
        source = root / "development-source.json"
        source.write_text(source.read_text() + "\n")

    substitute_pi(monkeypatch, mutate)
    result, receipt = launch(pilot, "input-drift")
    assert result.exit_code != 0 and receipt.project_drift_at_exit
    assert submit(pilot, "input-drift").exit_code != 0



@pytest.mark.parametrize("gate", [None, "confirmation-delivery"])
def test_recount_gate_is_operator_selected(pilot, monkeypatch, gate):
    source = pilot[0] / "confirmation-windows.csv"
    source.write_text(source.read_text().replace("c4,5,5", "c4,5,4"))
    assert approve(pilot, gate=gate).exit_code == 0

    def saved_reference(root):
        shutil.copyfile(root / "confirmation-source.json", root / "confirmation.json")

    substitute_pi(monkeypatch, saved_reference)
    result, receipt = launch(pilot, "conflicting-evidence")
    assert [item.status for item in receipt.confirmation_checks.audit.findings] == [
        "passed", "passed", "failed",
    ]
    assert receipt.approval.gates == ([gate] if gate else [])
    assert (result.exit_code == 0) is (gate is None)
    assert (submit(pilot, "conflicting-evidence").exit_code == 0) is (gate is None)


def test_unknown_gate_cannot_be_approved(pilot):
    result = approve(pilot, gate="missing")
    assert result.exit_code != 0
    assert not pilot[2].exists()



def test_operator_audit_ignores_workspace_module(pilot, monkeypatch):
    root, *_ = pilot
    shadow = root / "kestrel.py"
    shadow.write_text("raise AssertionError('workspace module imported')\n")
    monkeypatch.setenv("PYTHONPATH", str(root))
    assert approve(pilot, gate="confirmation-delivery").exit_code == 0
    substitute_pi(monkeypatch, calculate)
    result, receipt = launch(pilot, "isolated-audit")
    assert result.exit_code == 0, result.output
    assert receipt.confirmation_checks.status == "complete"
