"""Exercise batch-confounding assertions through the public audit interface."""

import json

import pytest
from typer.testing import CliRunner

from kestrel.cli import app

CLAIM = "Condition is fully confounded with any culture or batch effect."


@pytest.mark.parametrize(
    ("methods", "assignments", "status"),
    [
        (CLAIM, "condition\ncontrol\ntreated\n", "unverified"),
        (CLAIM, "condition,batch\ncontrol,A\ntreated,NA\n", "unverified"),
        (CLAIM, "condition,batch\ncontrol,A\ntreated,A\n", "failed"),
        (CLAIM, "condition,batch\ncontrol,A\ntreated,B\n", "passed"),
        ("Condition may be fully confounded with batch.", "condition\ncontrol\ntreated\n",
         "not_applicable"),
        ("Condition is not fully confounded with batch.", "condition\ncontrol\ntreated\n",
         "not_applicable"),
    ],
)
def test_batch_claim(tmp_path, methods, assignments, status):
    report_text = f"# Étude\n\n{methods}\n"
    (tmp_path / "methods.md").write_text(report_text)
    (tmp_path / "samples.csv").write_text(assignments)
    (tmp_path / "contrast.json").write_text(json.dumps({
        "condition_column": "condition", "groups": ["control", "treated"], "batch_column": "batch",
    }))
    manifest = tmp_path / "kestrel.verify.json"
    manifest.write_text(json.dumps({
        "schema_version": "kestrel.verification_project/v1",
        "objective": "Check a Fellow-style transcriptomic design claim.",
        "protocol": {"id": "design", "version": 1, "requirements": [{
            "id": "batch", "applies_to": "design", "verifier": "batch_confounding/v1",
            "obligation": "Categorical confounding claims require sample-level evidence.",
        }]},
        "subjects": [{"id": "contrast", "kind": "design", "evidence": {
            "methods": "methods.md", "samples": "samples.csv", "contrast": "contrast.json",
        }}],
    }))
    result = CliRunner().invoke(app, ["audit", str(manifest), "--json"])
    assert result.exit_code == 0, result.output
    finding, = json.loads(result.stdout)["findings"]
    assert finding["status"] == status
    if status != "not_applicable":
        span, = finding["spans"]
        assert span["line"] == 3
        assert report_text.encode()[span["start"]:span["end"]].decode() == methods


@pytest.mark.parametrize(
    ("statement", "status"),
    [
        ("1 of 2 modeled repeat keys.", "passed"),
        ("1 of 3 modeled repeat keys.", "failed"),
        ("1 of 3 input repeat keys.", "not_applicable"),
    ],
)
def test_fellow_style_subset_denominator(tmp_path, statement, status):
    import re

    from kestrel.verification.subset import project_subset_count

    (tmp_path / "report.md").write_text(f"# Étude\n\n{statement}\n")
    (tmp_path / "significant.csv").write_text("feature\nrepeat:A\n")
    (tmp_path / "modeled.csv").write_text("feature\nrepeat:A\nrepeat:B\ngene:C\n")
    pattern = re.compile("repeat:[A-Z]")
    projection = {
        "labels": ["modeled repeat keys"],
        "numerator": project_subset_count(tmp_path / "significant.csv", "feature", pattern)
        .model_dump(),
        "denominator": project_subset_count(tmp_path / "modeled.csv", "feature", pattern)
        .model_dump(),
    }
    (tmp_path / "counts.json").write_text(json.dumps(projection))
    project = tmp_path / "kestrel.verify.json"
    project.write_text(json.dumps({
        "schema_version": "kestrel.verification_project/v1",
        "objective": "Check a reported Fellow-style feature fraction.",
        "protocol": {"id": "prose", "version": 1, "requirements": [{
            "id": "fraction", "applies_to": "report", "verifier": "subset_fraction/v1",
            "obligation": "The reported fraction uses its modeled denominator.",
        }]},
        "subjects": [{"id": "methods", "kind": "report", "evidence": {
            "report": "report.md", "projection": "counts.json",
        }}],
    }))
    result = CliRunner().invoke(app, ["audit", str(project), "--json"])
    assert result.exit_code == 0, result.output
    finding, = json.loads(result.stdout)["findings"]
    assert finding["status"] == status
    if status == "failed":
        assert "1 of 2" in finding["detail"]
        assert finding["spans"][0]["line"] == 3
