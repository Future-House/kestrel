"""CLI contracts for the manifest-free checks."""

import hashlib
import json

import pytest
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.verification import Audit

runner = CliRunner()


def run_check(*args):
    return runner.invoke(app, ["verify", "first-check", *map(str, args)])


@pytest.mark.parametrize(
    ("confirmation", "normalized", "code"),
    [
        ("beta\nalpha\n", False, 0),
        ("alpha\nbeta\n", False, 0),
        ("observer-42\n", False, 1),
        ("OBSERVER42\n", False, 0),
        ("OBSERVER42\n", True, 1),
        ("OBSERVER43\n", True, 0),
        (None, False, 3),
        (None, True, 3),
        (" invalid \n", False, 2),
    ],
)
def test_split_rule_and_evidence(tmp_path, confirmation, normalized, code):
    development = tmp_path / "development.txt"
    development.write_text("observer-42\ngamma\n")
    holdout = tmp_path / "confirmation.txt"
    if confirmation is not None:
        holdout.write_text(confirmation)
    options = ["--normalize-ascii-hyphen-case"] if normalized else []
    result = run_check("split", development, holdout, *options)
    assert result.exit_code == code, result.output
    assert ("removing ASCII hyphens" if normalized else "exact matching") in result.output
    for label in ("Criterion", "Result", "Evidence", "Scope", "Next"):
        assert label in result.output
    assert str(development) in result.output
    assert str(holdout) in result.output

    record = run_check("split", development, holdout, *options, "--json")
    assert record.exit_code == code
    (finding,) = Audit.model_validate_json(record.stdout).findings
    assert finding.requirement.verifier == (
        "split_disjoint_ascii_hyphen_case/v1" if normalized else "split_disjoint/v1"
    )
    assert finding.evidence["confirmation"].state == ("missing" if confirmation is None else "read")
    assert (
        finding.evidence["development"].sha256
        == hashlib.sha256(development.read_bytes()).hexdigest()
    )
    assert (
        finding.outcome.assessment
        == {
            0: "determined",
            1: "determined",
            2: "technical_error",
            3: "missing_evidence",
        }[code]
    )


def test_metric_cli_preserves_decimal_tolerance(tmp_path):
    reported = tmp_path / "report.json"
    rerun = tmp_path / "rerun.json"
    reported.write_text('{"results":{"mae":0.4}}')
    rerun.write_text('{"results":{"mae":0.3}}')
    args = ("metric", reported, rerun, "--key", "results.mae", "--tolerance")
    for tolerance, code in (("0.1", 0), ("0.0999999999999999999", 1)):
        result = run_check(*args, tolerance, "--json")
        assert result.exit_code == code, result.output
        (comparison,) = json.loads(result.stdout)["findings"][0]["comparisons"]
        assert comparison["within_tolerance"] is (code == 0)
    rerun.write_text("{}")
    assert run_check(*args, "0.1").exit_code == 3
    rerun.write_text("not JSON")
    assert run_check(*args, "0.1").exit_code == 2
    assert run_check(*args, "-0.1").exit_code == 2


def test_quote_checks_literal_source_and_missing_file(tmp_path):
    excerpt = tmp_path / "excerpt.txt"
    excerpt.write_bytes(b"an exact claim\r\n")
    source = tmp_path / "source.txt"
    assert run_check("quote", excerpt, source).exit_code == 3
    source.write_text("Before an exact claim after.\n")
    assert run_check("quote", excerpt, source).exit_code == 0
    excerpt.write_text("An exact claim\n")
    assert run_check("quote", excerpt, source).exit_code == 1
    source.write_bytes(b"\xff")
    assert run_check("quote", excerpt, source).exit_code == 2


def test_identity_checks_saved_digest_and_exact_bytes(tmp_path):
    artifact = tmp_path / "received.csv"
    expected = hashlib.sha256(b"one,two").hexdigest()
    args = ("identity", artifact, "--expected", f"sha256:{expected}")
    assert run_check(*args).exit_code == 3
    artifact.write_bytes(b"one,two")
    assert run_check(*args).exit_code == 0
    artifact.write_bytes(b"one,two\n")
    assert run_check(*args).exit_code == 1
    artifact.unlink()
    artifact.mkdir()
    assert run_check(*args).exit_code == 2
