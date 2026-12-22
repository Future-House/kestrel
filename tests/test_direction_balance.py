"""Synthetic Fellow-style comparison of chromatin signal over paired windows."""

import json

import pytest
from typer.testing import CliRunner

from kestrel.cli import app

CLAIM = "If the ties are split evenly, the lower/higher split is about even."
HEADER = "class,n_lower,n_higher,n_ties,n_paired\n"


@pytest.mark.parametrize(
    ("statement", "rows", "status", "detail"),
    [
        (CLAIM, "Background,4,3,3,10\n", "passed", "55.00% lower"),
        (CLAIM, "Background,6,2,2,10\n", "failed", "70.00% lower and 30.00% higher"),
        (CLAIM, "Background,6,2,1,10\n", "unverified", "positive total"),
        (CLAIM, "Background,0,0,0,0\n", "unverified", "positive total"),
        (CLAIM, "Background,4,3,3,10\nBackground,4,3,3,10\n", "unverified", "exactly once"),
        (CLAIM, "Other,4,3,3,10\n", "unverified", "exactly once"),
        (CLAIM, "Background,-1,7,4,10\n", "unverified", "nonnegative integers"),
        (f"{CLAIM}\n{CLAIM}", "Background,4,3,3,10\n", "unverified", "exactly once"),
        ("No balance claim was made.", "Background,4,3,3,10\n", "not_applicable", "absent"),
    ],
)
def test_direction_balance(tmp_path, statement, rows, status, detail):
    report = f"# Étude\n\n{statement}\n"
    (tmp_path / "report.md").write_text(report, encoding="utf-8")
    (tmp_path / "windows.csv").write_text(HEADER + rows, encoding="utf-8")
    (tmp_path / "binding.json").write_text(json.dumps({
        "claim": CLAIM, "row_column": "class", "row_value": "Background",
        "lower_column": "n_lower", "higher_column": "n_higher",
        "tie_column": "n_ties", "total_column": "n_paired", "tolerance_pp": 5,
    }))
    manifest = tmp_path / "kestrel.verify.json"
    manifest.write_text(json.dumps({
        "schema_version": "kestrel.verification_project/v1",
        "objective": "Check a synthetic Fellow-style paired chromatin signal claim.",
        "protocol": {"id": "window-signal", "version": 1, "requirements": [{
            "id": "balance", "applies_to": "report", "verifier": "paired_direction_balance/v1",
            "obligation": "The selected paired directional count claim agrees with the report.",
        }]},
        "subjects": [{"id": "methods", "kind": "report", "evidence": {
            "report": "report.md", "table": "windows.csv", "binding": "binding.json",
        }}],
    }))
    result = CliRunner().invoke(app, ["audit", str(manifest), "--json"])
    assert result.exit_code == 0, result.output
    finding, = json.loads(result.stdout)["findings"]
    assert finding["status"] == status
    assert detail in finding["detail"]
    if statement == CLAIM:
        span, = finding["spans"]
        assert span["line"] == 3
        assert report.encode()[span["start"]:span["end"]].decode() == CLAIM
    if status in ("passed", "failed"):
        comparison, = finding["comparisons"]
        assert comparison["within_tolerance"] == (status == "passed")
