from __future__ import annotations

import csv
import json
from hashlib import sha256
from xml.etree import ElementTree

import pytest
from typer.testing import CliRunner

from kestrel.cli import app


def test_cost_report_preserves_coverage_and_does_not_double_count(tmp_path):
    pytest.importorskip("matplotlib")
    assignments = tmp_path / "assignments.csv"
    assignments.write_text(
        "case,step,execution_id\n"
        "Sample,First,a\nSample,First,a\nSample,First,b\nSample,First,c\n"
        "Sample,First,shared\nSample,Second,shared\nSample,Second,zero\nSample,Third,\n"
    )
    usage = tmp_path / "usage"
    usage.mkdir()
    for i, rows in enumerate(
        [(("a", 0.1), ("b", 0.2), ("shared", 8), ("zero", 0)), (("a", 0.1), ("b", 0.3))]
    ):
        (usage / f"{i}.json").write_text(
            json.dumps(
                {
                    "cost_usd": 90,
                    "subagent_cost_usd": 80,
                    "executions": [{"execution_id": key, "cost_usd": usd} for key, usd in rows],
                }
            )
        )
    out = tmp_path / "out"
    args = ["cost-report", str(assignments), str(usage), str(out)]
    runner = CliRunner()
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    with (out / "costs.csv").open(newline="") as stream:
        first, second, third = csv.DictReader(stream)
    assert first == dict(
        case="Sample",
        step="First",
        linked_executions="4",
        priced_executions="1",
        missing_usage="1",
        conflicting_usage="1",
        shared_executions="1",
        observed_usd="0.1",
    )
    assert second["observed_usd"] == "0" and second["priced_executions"] == "1"
    assert third["observed_usd"] == "" and third["linked_executions"] == "0"
    figure = out / "costs.svg"
    text = " ".join(ElementTree.parse(figure).getroot().itertext())
    assert "Provider-observed USD" in text and "No linked IDs" in text and "1/4 priced" in text
    assert "Sample" not in text
    assert "$0.10 (1/4 priced)" in text and "·" not in text
    assert "linked executions only" not in text
    caption = out / "report.md"
    assert "Sample" in caption.read_text() and "(costs.svg)" in caption.read_text()
    manifest = json.loads((out / "manifest.json").read_bytes())
    png = out / "costs.png"
    assert set(manifest["outputs"]) == {"costs.csv", figure.name, png.name, caption.name}
    for artifact in (figure, png, caption):
        assert manifest["outputs"][artifact.name] == sha256(artifact.read_bytes()).hexdigest()
    from PIL import Image

    with Image.open(png) as image:
        assert image.format == "PNG"
        image.load()
    assert runner.invoke(app, args).exit_code == 1
