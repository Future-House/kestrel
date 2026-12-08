from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from xml.etree import ElementTree

import pytest
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.reports.compare import (
    COMPARISON_SCHEMA_VERSION,
    ArmCostSummary,
    wilson_interval,
)


def _svg_text(path: Path) -> str:
    return " ".join(ElementTree.parse(path).getroot().itertext())


def _write_fixture_inputs(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    # Arm A: Kestrel run directory with monitor.json (lower-bound multi-turn posted spend)
    arm_a_dir = tmp_path / "arm_a_run"
    arm_a_dir.mkdir()
    (arm_a_dir / "monitor.json").write_text(
        json.dumps(
            {
                "schema_version": "kestrel.kosmos_monitor/v1",
                "session_id": "sess-a",
                "project_id": "proj-a",
                "elapsed_s": 420.0,
                "monitor_status": "completed",
                "posted_usd_is_lower_bound": True,
                "segments": [
                    {"starting_posted_usd": 0.0, "ending_posted_usd": 4.2},
                    {"starting_posted_usd": 4.2, "ending_posted_usd": 8.5},
                ],
                "spend": {
                    "usage_posted": True,
                    "posted_total_usd": 8.5,
                    "posted_usd_is_lower_bound": True,
                    "child_usage_status": "unknown",
                    "child_sessions_usage_complete": False,
                },
            }
        ),
        encoding="utf-8",
    )
    (arm_a_dir / "items.json").write_text(
        json.dumps(["item_1", "item_2", "item_3", "item_4"]),
        encoding="utf-8",
    )
    (arm_a_dir / "checks.json").write_text(
        json.dumps(
            {
                "schema_valid": {"n_passed": 4, "n_total": 4},
                "citation_linked": {"n_passed": 3, "n_total": 4},
            }
        ),
        encoding="utf-8",
    )

    # Arm B: JSON file with unposted spend (must never be coerced to $0)
    arm_b_file = tmp_path / "arm_b.json"
    arm_b_file.write_text(
        json.dumps(
            {
                "label": "Arm Beta",
                "items": ["item_2", "item_3", "item_5"],
                "deterministic_checks": {
                    "schema_valid": {"n_passed": 3, "n_total": 3},
                    "citation_linked": {"n_passed": 2, "n_total": 3},
                },
                "usage_posted": False,
                "posted_usd": None,
                "elapsed_s": 240.0,
                "run_status": "unknown_still_claimed",
            }
        ),
        encoding="utf-8",
    )

    # Working-anchor set (distinct from primary-source ground truth)
    anchor_file = tmp_path / "anchor.json"
    anchor_file.write_text(
        json.dumps(
            {
                "label": "Curated anchor set",
                "items": ["item_1", "item_2", "item_5", "item_6"],
            }
        ),
        encoding="utf-8",
    )

    # Blinded primary-source adjudication records
    audit_file = tmp_path / "audit.json"
    audit_file.write_text(
        json.dumps(
            {
                "records": [
                    {"arm": "arm_a", "supported": True, "arm_unique": True},
                    {"arm": "arm_a", "supported": True, "arm_unique": True},
                    {"arm": "arm_a", "supported": False, "arm_unique": False},
                    {"arm": "arm_a", "supported": True, "arm_unique": False},
                    {"arm": "arm_b", "supported": True, "arm_unique": True},
                    {"arm": "arm_b", "supported": False, "arm_unique": True},
                    {"arm": "arm_b", "supported": True, "arm_unique": False},
                ]
            }
        ),
        encoding="utf-8",
    )
    return arm_a_dir, arm_b_file, anchor_file, audit_file


def test_wilson_interval_bounds():
    assert wilson_interval(0, 0) == (None, None, None)
    rate, lo, hi = wilson_interval(8, 10)
    assert rate == pytest.approx(0.8)
    assert 0.45 < lo < 0.55
    assert 0.90 < hi < 0.98
    r0, lo0, hi0 = wilson_interval(0, 10)
    assert r0 == 0.0 and lo0 == 0.0 and 0.0 < hi0 < 0.35
    r1, lo1, hi1 = wilson_interval(10, 10)
    assert r1 == 1.0 and 0.65 < lo1 < 1.0 and hi1 == 1.0
    with pytest.raises(ValueError, match="Invalid blinded audit counts"):
        wilson_interval(5, 4)


def test_arm_cost_summary_forbids_unposted_numeric_spend():
    with pytest.raises(ValueError, match="posted_usd must be null"):
        ArmCostSummary(usage_posted=False, posted_usd=0.0)
    with pytest.raises(ValueError, match="posted_usd is required"):
        ArmCostSummary(usage_posted=True, posted_usd=None)


def test_compare_report_cli_full_outputs_and_figure_hygiene(tmp_path):
    pytest.importorskip("matplotlib")
    from PIL import Image

    arm_a_dir, arm_b_file, anchor_file, audit_file = _write_fixture_inputs(tmp_path)
    out_dir = tmp_path / "out_compare"
    study_title = "Synthetic Head-to-Head Evaluation"

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "compare-report",
            "--arm-a",
            str(arm_a_dir),
            "--arm-b",
            str(arm_b_file),
            "--label-a",
            "Arm Alpha",
            "--anchor",
            str(anchor_file),
            "--audit",
            str(audit_file),
            "--title",
            study_title,
            "--out",
            str(out_dir),
        ],
    )
    assert result.exit_code == 0, result.output

    comp = json.loads((out_dir / "comparison.json").read_text(encoding="utf-8"))
    assert comp["schema_version"] == COMPARISON_SCHEMA_VERSION
    assert comp["study_title"] == study_title

    # Overlap checks: A={1,2,3,4}, B={2,3,5} -> shared=2, A_only=2, B_only=1, union=5
    ov = comp["overlap"]
    assert ov["shared"] == 2
    assert ov["arm_a_only"] == 2
    assert ov["arm_b_only"] == 1
    assert ov["union"] == 5
    assert ov["jaccard"] == pytest.approx(2 / 5)
    assert ov["overlap_concordance"] == pytest.approx(2 / 3)

    # Working-anchor checks: anchor={1,2,5,6}
    wa = comp["working_anchor"]
    assert "not primary-source ground truth" in wa["caveat"]
    assert wa["arm_a"]["tp"] == 2
    assert wa["arm_a"]["recall"] == pytest.approx(2 / 4)
    assert wa["arm_a"]["precision"] == pytest.approx(2 / 4)
    assert wa["arm_a"]["f1"] == pytest.approx(0.5)
    assert wa["arm_b"]["tp"] == 2
    assert wa["arm_b"]["recall"] == pytest.approx(2 / 4)
    assert wa["arm_b"]["precision"] == pytest.approx(2 / 3)

    # Deterministic checks
    checks = {row["check_name"]: row for row in comp["deterministic_checks"]}
    assert checks["schema_valid"]["arm_a"]["pass_rate"] == pytest.approx(1.0)
    assert checks["citation_linked"]["arm_a"]["pass_rate"] == pytest.approx(0.75)
    assert checks["citation_linked"]["arm_b"]["pass_rate"] == pytest.approx(2 / 3)

    # Blinded audit with 95% Wilson CIs
    ba = comp["blinded_audit"]
    assert ba["overall"]["arm_a"]["n_supported"] == 3
    assert ba["overall"]["arm_a"]["n_audited"] == 4
    assert ba["overall"]["arm_a"]["support_rate"] == pytest.approx(0.75)
    assert ba["arm_unique"]["arm_b"]["n_supported"] == 1
    assert ba["arm_unique"]["arm_b"]["n_audited"] == 2

    # Cost & unposted spend discipline
    cost_a = comp["arm_a"]["cost"]
    assert cost_a["usage_posted"] is True
    assert cost_a["posted_usd"] == pytest.approx(8.5)
    assert cost_a["spend_bound"] == "lower_bound"
    assert cost_a["multi_turn"] is True
    assert cost_a["n_turns"] == 2
    assert cost_a["child_sessions_usage_complete"] is False

    cost_b = comp["arm_b"]["cost"]
    assert cost_b["usage_posted"] is False
    assert cost_b["posted_usd"] is None
    assert cost_b["spend_bound"] == "unknown"
    assert cost_b["usd_per_item"] is None

    # All 4 figure pairs rendered, valid PNGs, checksums verified, figure hygiene enforced
    expected_stems = {
        "overlap_and_anchor",
        "deterministic_checks",
        "blinded_support",
        "cost_and_yield",
    }
    assert {f["stem"] for f in comp["figures"]} == expected_stems
    for stem in expected_stems:
        svg_path = out_dir / f"{stem}.svg"
        png_path = out_dir / f"{stem}.png"
        assert svg_path.is_file() and png_path.is_file()
        assert comp["outputs"][svg_path.name] == sha256(svg_path.read_bytes()).hexdigest()
        assert comp["outputs"][png_path.name] == sha256(png_path.read_bytes()).hexdigest()
        text = _svg_text(svg_path)
        assert "\u00b7" not in text, f"Middle dot found in {svg_path.name}"
        assert study_title not in text, f"Study title leaked into {svg_path.name}"
        with Image.open(png_path) as img:
            assert img.format == "PNG"
            img.load()

    # Unposted spend must be called out explicitly and never shown as $0.00
    cost_svg_text = _svg_text(out_dir / "cost_and_yield.svg")
    assert "Unposted spend" in cost_svg_text
    assert "$0.00" not in cost_svg_text
    assert ">=$8.50" in cost_svg_text

    # Report markdown contains title, tables, caveats, and figure links
    md = (out_dir / "report.md").read_text(encoding="utf-8")
    assert f"# {study_title}" in md
    assert "Working-anchor agreement" in md
    assert "not primary-source ground truth" in md
    assert "Blinded primary-source adjudication" in md
    assert "| Arm Beta | Unposted | unknown |" in md
    assert "(overlap_and_anchor.svg)" in md
    assert "(cost_and_yield.svg)" in md

    # Refuses to overwrite existing output directory
    rerun = runner.invoke(
        app,
        [
            "compare-report",
            "--arm-a",
            str(arm_a_dir),
            "--arm-b",
            str(arm_b_file),
            "--out",
            str(out_dir),
        ],
    )
    assert rerun.exit_code == 1


def test_compare_report_deterministic_svg_png_and_canonical_input_roundtrip(tmp_path):
    pytest.importorskip("matplotlib")
    arm_a_dir, arm_b_file, anchor_file, audit_file = _write_fixture_inputs(tmp_path)
    out1 = tmp_path / "run1"
    out2 = tmp_path / "run2"
    out3 = tmp_path / "from_canonical"

    runner = CliRunner()
    common_args = [
        "compare-report",
        "--arm-a",
        str(arm_a_dir),
        "--arm-b",
        str(arm_b_file),
        "--label-a",
        "Arm Alpha",
        "--anchor",
        str(anchor_file),
        "--audit",
        str(audit_file),
    ]
    assert runner.invoke(app, [*common_args, "--out", str(out1)]).exit_code == 0
    assert runner.invoke(app, [*common_args, "--out", str(out2)]).exit_code == 0

    for name in (
        "comparison.json",
        "report.md",
        "overlap_and_anchor.svg",
        "overlap_and_anchor.png",
        "deterministic_checks.svg",
        "deterministic_checks.png",
        "blinded_support.svg",
        "blinded_support.png",
        "cost_and_yield.svg",
        "cost_and_yield.png",
    ):
        assert (out1 / name).read_bytes() == (out2 / name).read_bytes(), (
            f"Non-deterministic: {name}"
        )

    # Re-render from canonical comparison.json
    res3 = runner.invoke(
        app,
        ["compare-report", "--input", str(out1 / "comparison.json"), "--out", str(out3)],
    )
    assert res3.exit_code == 0, res3.output
    assert (out3 / "report.md").read_bytes() == (out1 / "report.md").read_bytes()
    assert (out3 / "overlap_and_anchor.svg").read_bytes() == (
        out1 / "overlap_and_anchor.svg"
    ).read_bytes()


def test_compare_report_cli_validation_and_no_figures(tmp_path):
    arm_a_dir, arm_b_file, _, _ = _write_fixture_inputs(tmp_path)
    runner = CliRunner()

    # Missing inputs
    res_missing = runner.invoke(app, ["compare-report", "--out", str(tmp_path / "m")])
    assert res_missing.exit_code == 1

    # Conflicting --input and --arm-a
    res_conflict = runner.invoke(
        app,
        [
            "compare-report",
            "--input",
            str(arm_b_file),
            "--arm-a",
            str(arm_a_dir),
            "--out",
            str(tmp_path / "c"),
        ],
    )
    assert res_conflict.exit_code == 1

    # --no-figures writes JSON and Markdown only
    out_nf = tmp_path / "no_figs"
    res_nf = runner.invoke(
        app,
        [
            "compare-report",
            "--arm-a",
            str(arm_a_dir),
            "--arm-b",
            str(arm_b_file),
            "--no-figures",
            "--out",
            str(out_nf),
        ],
    )
    assert res_nf.exit_code == 0, res_nf.output
    assert (out_nf / "comparison.json").is_file()
    assert (out_nf / "report.md").is_file()
    assert list(out_nf.glob("*.svg")) == []
    assert list(out_nf.glob("*.png")) == []
