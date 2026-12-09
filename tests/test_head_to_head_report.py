from __future__ import annotations

import json
import re
from hashlib import sha256
from pathlib import Path
from xml.etree import ElementTree

import pytest

from kestrel.reports import head_to_head as h2h
from kestrel.reports.head_to_head import (
    ArmCostYield,
    BlindedSupportStratum,
    CheckPassRate,
    HeadToHeadSpec,
    OverlapMetrics,
    wilson_ci_95,
    write_head_to_head_report,
)


def _sample_spec(*, unposted_b: bool = False) -> HeadToHeadSpec:
    arm_b_cost = (
        ArmCostYield(
            label="Candidate",
            yield_count=310.0,
            yield_ci95=(280.0, 340.0),
            spend_usd=None,
            spend_bound="unposted",
            spend_caveat="usage not yet posted",
        )
        if unposted_b
        else ArmCostYield(
            label="Candidate",
            yield_count=310.0,
            yield_ci95=(280.0, 340.0),
            spend_usd=34.82,
            spend_bound="lower_bound",
            spend_caveat="lower bound, multi-turn",
        )
    )
    return HeadToHeadSpec(
        title="Head-to-head A/B comparison",
        subtitle="Synthetic domain-agnostic comparison fixture.",
        arm_a_label="Control",
        arm_b_label="Candidate",
        overlap=OverlapMetrics(
            arm_a_only=240,
            overlap=180,
            arm_b_only=150,
            recall=180 / 420,
            precision=180 / 330,
            f1=2 * (180 / 420) * (180 / 330) / ((180 / 420) + (180 / 330)),
            jaccard=180 / 570,
            concordance={
                "Shared source": 0.62,
                "Label agreement": 0.91,
            },
            unit_label="Distinct items",
        ),
        deterministic_checks=[
            CheckPassRate("Schema valid", 0.99, 1.00),
            CheckPassRate("Source resolved", 0.97, 0.98),
            CheckPassRate("Non-retracted", 1.00, 0.995),
            CheckPassRate("Year match", 0.94, None),
        ],
        blinded_support=[
            BlindedSupportStratum("Overall", 36, 40, 31, 35),
            BlindedSupportStratum("Arm-unique", 21, 25, 16, 20),
            BlindedSupportStratum("Overlap", 15, 15, 15, 15),
        ],
        cost_yield=(
            ArmCostYield(
                label="Control",
                yield_count=380.0,
                yield_ci95=(345.0, 405.0),
                spend_usd=122.73,
                spend_bound="lower_bound",
                spend_caveat="lower bound, partial children",
            ),
            arm_b_cost,
        ),
    )


def test_wilson_ci_95_bounds() -> None:
    assert wilson_ci_95(0, 0) is None
    rate, lo, hi = wilson_ci_95(9, 10)
    assert rate == pytest.approx(0.9)
    assert 0.55 < lo < rate < hi < 1.0


def test_head_to_head_report_renders_svgs_pngs_and_enforces_figure_rules(tmp_path: Path) -> None:
    pytest.importorskip("matplotlib")
    from PIL import Image

    out = write_head_to_head_report(_sample_spec(unposted_b=False), tmp_path / "ab_report")
    manifest = json.loads((out / "manifest.json").read_bytes())
    assert manifest["schema_version"] == "kestrel.head_to_head_report/v1"

    expected_stems = [
        "head_to_head_summary",
        "overlap_agreement",
        "deterministic_checks",
        "blinded_support",
        "cost_vs_yield",
    ]
    for stem in expected_stems:
        svg_path = out / f"{stem}.svg"
        png_path = out / f"{stem}.png"
        assert svg_path.is_file()
        assert png_path.is_file()
        assert manifest["outputs"][svg_path.name] == sha256(svg_path.read_bytes()).hexdigest()
        assert manifest["outputs"][png_path.name] == sha256(png_path.read_bytes()).hexdigest()

        svg_text = " ".join(ElementTree.parse(svg_path).getroot().itertext())
        # No titles/subtitles inside image; no middle-dot separators
        assert "Head-to-head A/B comparison" not in svg_text
        assert "Synthetic domain-agnostic comparison fixture" not in svg_text
        assert "·" not in svg_text

        with Image.open(png_path) as img:
            assert img.format == "PNG"
            img.load()

    summary_text = " ".join(
        ElementTree.parse(out / "head_to_head_summary.svg").getroot().itertext()
    )
    for token in (
        "A",
        "B",
        "C",
        "D",
        "Working-anchor agreement (%)",
        "Provider-observed spend (USD)",
    ):
        assert token in summary_text
    assert ">= $122.73" in summary_text
    assert ">= $34.82" in summary_text

    report_md = (out / "report.md").read_text(encoding="utf-8")
    assert "# Head-to-head A/B comparison" in report_md
    assert "not ground-truth precision" in report_md

    with pytest.raises(FileExistsError):
        write_head_to_head_report(_sample_spec(), out, overwrite=False)


def test_head_to_head_unposted_spend_never_plotted_as_zero(tmp_path: Path) -> None:
    pytest.importorskip("matplotlib")
    out = write_head_to_head_report(_sample_spec(unposted_b=True), tmp_path / "unposted_report")
    cost_text = " ".join(ElementTree.parse(out / "cost_vs_yield.svg").getroot().itertext())
    assert "Spend unposted" in cost_text
    assert "Candidate: $0.00" not in cost_text
    assert "·" not in cost_text
    report_md = (out / "report.md").read_text(encoding="utf-8")
    assert "unposted (not plotted as $0)" in report_md


def test_head_to_head_module_stays_domain_agnostic() -> None:
    src = Path(h2h.__file__).read_text(encoding="utf-8").lower()
    forbidden = re.compile(
        r"\b(dto|plaque|atherosclero|pmid|gene_symbol|perturbation_direction|discovery_pass1)\b"
    )
    assert forbidden.search(src) is None
