"""Generic head-to-head A/B comparison figures and structured report artifacts.

Renders publication-ready SVG and PNG figures using ``kestrel.reports.figures``.
Titles, subtitles, and explanatory captions stay in the accompanying Markdown report,
outside the figure images, with no middle-dot separators inside figures.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import Any

from kestrel.reports.figures import figure_size, publication_style, renderer_versions, save_figure

REPORT_SCHEMA = "kestrel.head_to_head_report/v1"

# Colorblind-safe Okabe-Ito palette
_COLOR_ARM_A = "#0072B2"
_COLOR_ARM_B = "#D55E00"
_COLOR_OVERLAP = "#009E73"
_COLOR_MUTED = "#7A7A7A"
_COLOR_GRID = "#E2E2E2"
_COLOR_UNPOSTED_BG = "#F6F6F6"


def wilson_ci_95(
    successes: int,
    total: int,
    *,
    z: float = 1.959963984540054,
) -> tuple[float, float, float] | None:
    """Return ``(rate, ci_low, ci_high)`` using the 95% Wilson score interval."""
    if total < 0 or successes < 0 or successes > total:
        raise ValueError(f"Invalid binomial counts: successes={successes}, total={total}")
    if total == 0:
        return None
    p = successes / total
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)) / denom
    return (p, max(0.0, center - half), min(1.0, center + half))


@dataclass(frozen=True)
class OverlapMetrics:
    """Set partition, working-anchor agreement, and overlap concordance metrics."""

    arm_a_only: int
    overlap: int
    arm_b_only: int
    recall: float | None = None
    precision: float | None = None
    f1: float | None = None
    jaccard: float | None = None
    concordance: Mapping[str, float | None] = field(default_factory=dict)
    unit_label: str = "Distinct items"


@dataclass(frozen=True)
class CheckPassRate:
    """Deterministic check pass rate for Arm A and Arm B (values in [0, 1] or None)."""

    label: str
    arm_a_rate: float | None
    arm_b_rate: float | None


@dataclass(frozen=True)
class BlindedSupportStratum:
    """Blinded support-rate counts for one stratum (e.g., Overall, Arm-unique, Overlap)."""

    label: str
    arm_a_supported: int
    arm_a_total: int
    arm_b_supported: int
    arm_b_total: int


@dataclass(frozen=True)
class ArmCostYield:
    """Spend and yield summary for one arm, preserving missing-spend and bound caveats."""

    label: str
    yield_count: float
    yield_ci95: tuple[float, float] | None = None
    spend_usd: float | None = None
    spend_bound: str = "exact"  # "exact" | "lower_bound" | "upper_bound" | "unposted"
    spend_caveat: str | None = None
    yield_label: str = "Estimated supported yield"


@dataclass(frozen=True)
class HeadToHeadSpec:
    """Domain-agnostic specification for a head-to-head A/B comparison report."""

    title: str
    arm_a_label: str
    arm_b_label: str
    overlap: OverlapMetrics
    deterministic_checks: Sequence[CheckPassRate]
    blinded_support: Sequence[BlindedSupportStratum]
    cost_yield: tuple[ArmCostYield, ArmCostYield]
    subtitle: str | None = None
    notes: str | None = None
    anchor_note: str = (
        "Recall, precision, F1, and Jaccard measure working-anchor agreement against Arm A, "
        "not ground-truth precision."
    )


def _format_pct(value: float | None) -> str:
    return "N/A" if value is None else f"{value * 100.0:.1f}%"


def _add_panel_label(ax: Any, label: str) -> None:
    ax.text(
        -0.14,
        1.04,
        label,
        transform=ax.transAxes,
        fontsize=11,
        fontweight="bold",
        va="bottom",
        ha="left",
    )


def _draw_overlap_and_agreement(
    ax_bar: Any,
    ax_metrics: Any,
    overlap: OverlapMetrics,
    arm_a_label: str,
    arm_b_label: str,
) -> None:
    union_total = overlap.arm_a_only + overlap.overlap + overlap.arm_b_only
    union_scale = max(union_total, 1)
    segments = [
        (overlap.arm_a_only, _COLOR_ARM_A, f"{arm_a_label} only"),
        (overlap.overlap, _COLOR_OVERLAP, "Overlap"),
        (overlap.arm_b_only, _COLOR_ARM_B, f"{arm_b_label} only"),
    ]
    left = 0
    for val, color, lbl in segments:
        if val > 0:
            ax_bar.barh(0, val, left=left, height=0.52, color=color, label=lbl, zorder=3)
            if val / union_scale >= 0.08:
                ax_bar.text(
                    left + val / 2.0,
                    0,
                    str(val),
                    ha="center",
                    va="center",
                    fontsize=8,
                    color="white",
                    fontweight="bold",
                    zorder=4,
                )
        left += val
    ax_bar.set_yticks([0], [overlap.unit_label])
    ax_bar.set_xlim(0, union_scale * 1.05)
    ax_bar.set_xlabel(f"Union count (n = {union_total})")
    ax_bar.grid(axis="x", color=_COLOR_GRID, linewidth=0.6)
    ax_bar.set_axisbelow(True)
    ax_bar.legend(
        loc="upper center",
        bbox_to_anchor=(0.5, -0.45),
        ncol=3,
        frameon=False,
        fontsize=8,
    )

    metric_rows: list[tuple[str, float | None, str]] = [
        ("Anchor recall", overlap.recall, _COLOR_ARM_A),
        ("Anchor precision", overlap.precision, _COLOR_ARM_A),
        ("Anchor F1", overlap.f1, _COLOR_ARM_A),
        ("Jaccard", overlap.jaccard, _COLOR_ARM_A),
    ]
    for name, val in overlap.concordance.items():
        metric_rows.append((str(name), val, _COLOR_OVERLAP))

    y_pos = list(range(len(metric_rows)))
    for idx, (_name, val, color) in enumerate(metric_rows):
        if val is None:
            ax_metrics.text(
                0.02, idx, "N/A", va="center", ha="left", fontsize=8, color=_COLOR_MUTED
            )
        else:
            ax_metrics.barh(idx, val * 100.0, height=0.58, color=color, zorder=3)
            ax_metrics.text(
                min(val * 100.0 + 1.8, 102.0),
                idx,
                f"{val * 100.0:.1f}%",
                va="center",
                ha="left",
                fontsize=8,
            )
    ax_metrics.set_yticks(y_pos, [r[0] for r in metric_rows])
    ax_metrics.set_ylim(len(metric_rows) - 0.5, -0.5)
    ax_metrics.set_xlim(0, 115)
    ax_metrics.set_xlabel("Working-anchor agreement and concordance (%)")
    ax_metrics.grid(axis="x", color=_COLOR_GRID, linewidth=0.6)
    ax_metrics.set_axisbelow(True)


def _draw_overlap_compact(
    ax: Any,
    overlap: OverlapMetrics,
    arm_a_label: str,
    arm_b_label: str,
) -> None:
    """Single-axis compact view of overlap agreement and concordance for the 2x2 summary."""
    metric_rows: list[tuple[str, float | None, str]] = [
        ("Anchor recall", overlap.recall, _COLOR_ARM_A),
        ("Anchor precision", overlap.precision, _COLOR_ARM_A),
        ("Anchor F1", overlap.f1, _COLOR_ARM_A),
        ("Jaccard", overlap.jaccard, _COLOR_ARM_A),
    ]
    for name, val in overlap.concordance.items():
        metric_rows.append((str(name), val, _COLOR_OVERLAP))

    for idx, (_name, val, color) in enumerate(metric_rows):
        if val is None:
            ax.text(2.0, idx, "N/A", va="center", ha="left", fontsize=7.5, color=_COLOR_MUTED)
        else:
            ax.barh(idx, val * 100.0, height=0.58, color=color, zorder=3)
            ax.text(
                val * 100.0 + 1.8,
                idx,
                f"{val * 100.0:.1f}%",
                va="center",
                ha="left",
                fontsize=7.5,
            )
    ax.set_yticks(range(len(metric_rows)), [r[0] for r in metric_rows])
    ax.set_ylim(len(metric_rows) - 0.5, -0.5)
    ax.set_xlim(0, 122)
    partition_note = (
        f"{arm_a_label} only: {overlap.arm_a_only}, "
        f"Overlap: {overlap.overlap}, "
        f"{arm_b_label} only: {overlap.arm_b_only}"
    )
    ax.set_xlabel(f"Working-anchor agreement (%)\n{partition_note}")
    ax.grid(axis="x", color=_COLOR_GRID, linewidth=0.6)
    ax.set_axisbelow(True)


def _draw_deterministic_checks(
    ax: Any,
    checks: Sequence[CheckPassRate],
    arm_a_label: str,
    arm_b_label: str,
    *,
    show_legend: bool = True,
) -> None:
    if not checks:
        ax.text(0.5, 0.5, "No deterministic checks supplied", ha="center", va="center", fontsize=8)
        ax.set_xticks([])
        ax.set_yticks([])
        return

    bar_h = 0.34
    for idx, row in enumerate(checks):
        y_a = idx - bar_h / 2.0
        y_b = idx + bar_h / 2.0
        if row.arm_a_rate is not None:
            ax.barh(
                y_a,
                row.arm_a_rate * 100.0,
                height=bar_h,
                color=_COLOR_ARM_A,
                label=arm_a_label if idx == 0 else None,
                zorder=3,
            )
            ax.text(
                row.arm_a_rate * 100.0 + 1.5,
                y_a,
                f"{row.arm_a_rate * 100.0:.1f}%",
                va="center",
                ha="left",
                fontsize=7.5,
            )
        else:
            ax.text(1.5, y_a, "N/A", va="center", ha="left", fontsize=7.5, color=_COLOR_MUTED)

        if row.arm_b_rate is not None:
            ax.barh(
                y_b,
                row.arm_b_rate * 100.0,
                height=bar_h,
                color=_COLOR_ARM_B,
                label=arm_b_label if idx == 0 else None,
                zorder=3,
            )
            ax.text(
                row.arm_b_rate * 100.0 + 1.5,
                y_b,
                f"{row.arm_b_rate * 100.0:.1f}%",
                va="center",
                ha="left",
                fontsize=7.5,
            )
        else:
            ax.text(1.5, y_b, "N/A", va="center", ha="left", fontsize=7.5, color=_COLOR_MUTED)

    ax.set_yticks(range(len(checks)), [c.label for c in checks])
    ax.set_ylim(len(checks) - 0.5, -0.5)
    ax.set_xlim(0, 118)
    ax.set_xlabel("Deterministic check pass rate (%)")
    ax.grid(axis="x", color=_COLOR_GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    if show_legend:
        ax.legend(loc="lower right", frameon=True, facecolor="white", framealpha=0.9, fontsize=8)


def _draw_blinded_support(
    ax: Any,
    strata: Sequence[BlindedSupportStratum],
    arm_a_label: str,
    arm_b_label: str,
    *,
    show_legend: bool = True,
) -> None:
    if not strata:
        ax.text(
            0.5, 0.5, "No blinded support strata supplied", ha="center", va="center", fontsize=8
        )
        ax.set_xticks([])
        ax.set_yticks([])
        return

    offset = 0.16
    a_labeled = False
    b_labeled = False
    for idx, row in enumerate(strata):
        ci_a = wilson_ci_95(row.arm_a_supported, row.arm_a_total)
        ci_b = wilson_ci_95(row.arm_b_supported, row.arm_b_total)
        y_a = idx - offset
        y_b = idx + offset

        if ci_a is not None:
            rate, lo, hi = ci_a
            ax.errorbar(
                rate * 100.0,
                y_a,
                xerr=[[(rate - lo) * 100.0], [(hi - rate) * 100.0]],
                fmt="o",
                color=_COLOR_ARM_A,
                capsize=3,
                markersize=5,
                linewidth=1.3,
                label=arm_a_label if not a_labeled else None,
                zorder=4,
            )
            a_labeled = True
            ax.text(
                min(hi * 100.0 + 2.0, 102.0),
                y_a,
                f"{rate * 100.0:.1f}% ({row.arm_a_supported}/{row.arm_a_total})",
                va="center",
                ha="left",
                fontsize=7.5,
            )
        else:
            ax.text(
                2.0, y_a, "Unscored (0/0)", va="center", ha="left", fontsize=7.5, color=_COLOR_MUTED
            )

        if ci_b is not None:
            rate, lo, hi = ci_b
            ax.errorbar(
                rate * 100.0,
                y_b,
                xerr=[[(rate - lo) * 100.0], [(hi - rate) * 100.0]],
                fmt="s",
                color=_COLOR_ARM_B,
                capsize=3,
                markersize=5,
                linewidth=1.3,
                label=arm_b_label if not b_labeled else None,
                zorder=4,
            )
            b_labeled = True
            ax.text(
                min(hi * 100.0 + 2.0, 102.0),
                y_b,
                f"{rate * 100.0:.1f}% ({row.arm_b_supported}/{row.arm_b_total})",
                va="center",
                ha="left",
                fontsize=7.5,
            )
        else:
            ax.text(
                2.0, y_b, "Unscored (0/0)", va="center", ha="left", fontsize=7.5, color=_COLOR_MUTED
            )

    ax.set_yticks(range(len(strata)), [s.label for s in strata])
    ax.set_ylim(len(strata) - 0.5, -0.5)
    ax.set_xlim(0, 148)
    ax.set_xlabel("Blinded support rate, 95% Wilson CI (%)")
    ax.grid(axis="x", color=_COLOR_GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    if show_legend and (a_labeled or b_labeled):
        ax.legend(
            loc="upper center",
            bbox_to_anchor=(0.5, -0.22),
            ncol=2,
            frameon=False,
            fontsize=8,
        )


def _draw_cost_vs_yield(
    ax: Any,
    arms: tuple[ArmCostYield, ArmCostYield],
) -> None:
    colors = (_COLOR_ARM_A, _COLOR_ARM_B)
    markers = ("o", "s")

    posted = [
        (arm, col, mk)
        for arm, col, mk in zip(arms, colors, markers, strict=True)
        if arm.spend_usd is not None and arm.spend_bound != "unposted"
    ]
    unposted = [
        (arm, col, mk)
        for arm, col, mk in zip(arms, colors, markers, strict=True)
        if arm.spend_usd is None or arm.spend_bound == "unposted"
    ]

    max_y = max(
        (
            max(arm.yield_count, arm.yield_ci95[1] if arm.yield_ci95 else arm.yield_count)
            for arm in arms
        ),
        default=1.0,
    )
    max_y = max(max_y, 1.0)
    max_x = max(
        (float(arm.spend_usd) for arm, _, _ in posted if arm.spend_usd is not None), default=0.0
    )
    x_right = max(max_x * 1.42, 10.0) if posted else 10.0

    for idx, (arm, color, marker) in enumerate(posted):
        assert arm.spend_usd is not None
        x = float(arm.spend_usd)
        y = float(arm.yield_count)
        if arm.yield_ci95 is not None:
            lo, hi = arm.yield_ci95
            ax.errorbar(
                x,
                y,
                yerr=[[max(0.0, y - lo)], [max(0.0, hi - y)]],
                fmt=marker,
                color=color,
                capsize=3,
                markersize=6,
                linewidth=1.3,
                label=arm.label,
                zorder=4,
            )
        else:
            ax.plot(x, y, marker=marker, color=color, markersize=6, label=arm.label, zorder=4)

        bound_prefix = ""
        if arm.spend_bound == "lower_bound":
            bound_prefix = ">= "
            ax.annotate(
                "",
                xy=(x + x_right * 0.10, y),
                xytext=(x, y),
                arrowprops={"arrowstyle": "->", "color": color, "lw": 1.3},
                zorder=4,
            )
        elif arm.spend_bound == "upper_bound":
            bound_prefix = "<= "
            ax.annotate(
                "",
                xy=(max(0.0, x - x_right * 0.10), y),
                xytext=(x, y),
                arrowprops={"arrowstyle": "->", "color": color, "lw": 1.3},
                zorder=4,
            )

        # Keep labels inside axes bounds by staggering above (idx 0) and below (idx 1)
        # and anchoring right-side points to the left when x > 0.55 * x_right.
        note_parts = [f"{arm.label}: {bound_prefix}${x:,.2f}"]
        if arm.spend_caveat:
            note_parts.append(f"({arm.spend_caveat})")
        place_above = idx % 2 == 0
        ha = "right" if x > x_right * 0.52 else "left"
        dx = -4 if ha == "right" else 4
        dy = 12 if place_above else -14
        va = "bottom" if place_above else "top"
        ax.annotate(
            "\n".join(note_parts),
            xy=(x, y),
            xytext=(dx, dy),
            textcoords="offset points",
            fontsize=7.0,
            color="#222222",
            va=va,
            ha=ha,
            annotation_clip=True,
        )

    if unposted:
        # Place unposted arms in an explicit shaded right-hand band, never at $0.
        band_start = x_right * 1.05
        band_x = x_right * 1.24
        ax.axvspan(band_start, x_right * 1.42, color=_COLOR_UNPOSTED_BG, zorder=1)
        ax.axvline(band_start, color="#BBBBBB", linestyle="--", linewidth=0.8, zorder=2)
        for arm, color, marker in unposted:
            y = float(arm.yield_count)
            ax.plot(
                band_x,
                y,
                marker=marker,
                markerfacecolor="white",
                markeredgecolor=color,
                markeredgewidth=1.6,
                markersize=6.5,
                label=f"{arm.label} (unposted spend)",
                zorder=4,
            )
            caveat = f"\n({arm.spend_caveat})" if arm.spend_caveat else ""
            ax.annotate(
                f"{arm.label}: Spend unposted{caveat}",
                xy=(band_x, y),
                xytext=(-4, 8),
                textcoords="offset points",
                fontsize=7.0,
                color="#444444",
                va="bottom",
                ha="right",
                annotation_clip=True,
            )
        ax.set_xlim(0, x_right * 1.42)
    else:
        ax.set_xlim(0, x_right)

    ax.set_ylim(0, max_y * 1.38)
    ax.set_xlabel("Provider-observed spend (USD)")
    ax.set_ylabel(arms[0].yield_label)
    ax.grid(True, color=_COLOR_GRID, linewidth=0.6)
    ax.set_axisbelow(True)


def render_overlap_and_agreement(
    overlap: OverlapMetrics,
    arm_a_label: str,
    arm_b_label: str,
    path: Path,
) -> tuple[Path, Path]:
    """Render Panel A (set partition + working-anchor agreement/concordance)."""
    from matplotlib.figure import Figure

    with publication_style():
        fig = Figure(figsize=figure_size("stacked"), layout="constrained")
        ax_bar, ax_metrics = fig.subplots(
            2, 1, gridspec_kw={"height_ratios": [1.0, 2.3]}
        )
        _draw_overlap_and_agreement(ax_bar, ax_metrics, overlap, arm_a_label, arm_b_label)
        return save_figure(fig, path)


def render_deterministic_checks(
    checks: Sequence[CheckPassRate],
    arm_a_label: str,
    arm_b_label: str,
    path: Path,
) -> tuple[Path, Path]:
    """Render Panel B (deterministic check pass rates by arm)."""
    from matplotlib.figure import Figure

    rows = max(len(checks), 2)
    with publication_style():
        fig = Figure(figsize=figure_size("bars", rows=rows), layout="constrained")
        ax = fig.subplots()
        _draw_deterministic_checks(ax, checks, arm_a_label, arm_b_label, show_legend=True)
        return save_figure(fig, path)


def render_blinded_support(
    strata: Sequence[BlindedSupportStratum],
    arm_a_label: str,
    arm_b_label: str,
    path: Path,
) -> tuple[Path, Path]:
    """Render Panel C (blinded support-rate estimates with 95% Wilson CIs)."""
    from matplotlib.figure import Figure

    rows = max(len(strata), 2)
    with publication_style():
        fig = Figure(figsize=figure_size("bars", rows=rows), layout="constrained")
        ax = fig.subplots()
        _draw_blinded_support(ax, strata, arm_a_label, arm_b_label, show_legend=True)
        return save_figure(fig, path)


def render_cost_vs_yield(
    arms: tuple[ArmCostYield, ArmCostYield],
    path: Path,
) -> tuple[Path, Path]:
    """Render Panel D (provider-observed spend vs yield with bound/unposted caveats)."""
    from matplotlib.figure import Figure

    with publication_style():
        fig = Figure(figsize=figure_size("double_column"), layout="constrained")
        ax = fig.subplots()
        _draw_cost_vs_yield(ax, arms)
        return save_figure(fig, path)


def render_head_to_head_summary(spec: HeadToHeadSpec, path: Path) -> tuple[Path, Path]:
    """Render the combined 2x2 head-to-head summary figure (panels A, B, C, D).

    Contains no figure title, subtitle, or middle-dot separators inside the image.
    """
    from matplotlib.figure import Figure
    from matplotlib.patches import Patch

    with publication_style():
        fig = Figure(figsize=(10.0, 6.8), layout="constrained")
        (ax_a, ax_b), (ax_c, ax_d) = fig.subplots(2, 2)

        _draw_overlap_compact(ax_a, spec.overlap, spec.arm_a_label, spec.arm_b_label)
        _add_panel_label(ax_a, "A")

        _draw_deterministic_checks(
            ax_b, spec.deterministic_checks, spec.arm_a_label, spec.arm_b_label, show_legend=False
        )
        _add_panel_label(ax_b, "B")

        _draw_blinded_support(
            ax_c, spec.blinded_support, spec.arm_a_label, spec.arm_b_label, show_legend=False
        )
        _add_panel_label(ax_c, "C")

        _draw_cost_vs_yield(ax_d, spec.cost_yield)
        _add_panel_label(ax_d, "D")

        fig.legend(
            [Patch(color=_COLOR_ARM_A), Patch(color=_COLOR_ARM_B), Patch(color=_COLOR_OVERLAP)],
            [spec.arm_a_label, spec.arm_b_label, "Overlap / concordance"],
            loc="outside lower center",
            ncol=3,
            frameon=False,
            fontsize=8.5,
        )

        return save_figure(fig, path)


def _spec_to_json_dict(spec: HeadToHeadSpec) -> dict[str, Any]:
    raw = asdict(spec)
    raw["overlap"]["concordance"] = dict(spec.overlap.concordance)
    return raw


def _write_markdown_report(spec: HeadToHeadSpec, out_dir: Path) -> Path:
    lines = [f"# {spec.title}", ""]
    if spec.subtitle:
        lines.extend([spec.subtitle, ""])
    lines.extend(
        [
            f"Arms compared: **{spec.arm_a_label}** (Arm A) vs **{spec.arm_b_label}** (Arm B).",
            "",
            f"{spec.anchor_note}",
            "",
            "## Combined summary",
            "",
            "![Head-to-head A/B comparison summary](head_to_head_summary.svg)",
            "",
            "Panel A shows working-anchor agreement (recall, precision, F1, Jaccard) and overlap "
            "concordance alongside set-partition counts. Panel B compares deterministic check pass "
            "rates across arms. Panel C shows blinded support-rate estimates with 95% Wilson score "
            "confidence intervals. Panel D plots provider-observed spend against yield, with "
            "explicit bound arrows or an unposted-spend band when spend is incomplete or absent.",
            "",
            "## Individual panels",
            "",
            "- [Panel A: Set overlap and working-anchor agreement](overlap_agreement.svg) "
            "([PNG](overlap_agreement.png))",
            "- [Panel B: Deterministic check pass rates](deterministic_checks.svg) "
            "([PNG](deterministic_checks.png))",
            "- [Panel C: Blinded support rates with 95% Wilson CIs](blinded_support.svg) "
            "([PNG](blinded_support.png))",
            "- [Panel D: Spend vs yield](cost_vs_yield.svg) ([PNG](cost_vs_yield.png))",
            "",
            "## Spend caveats",
            "",
        ]
    )
    for arm in spec.cost_yield:
        if arm.spend_usd is None or arm.spend_bound == "unposted":
            spend_str = "unposted (not plotted as $0)"
        else:
            prefix = (
                ">= "
                if arm.spend_bound == "lower_bound"
                else "<= "
                if arm.spend_bound == "upper_bound"
                else ""
            )
            spend_str = f"{prefix}${arm.spend_usd:,.2f}"
        caveat = f" ({arm.spend_caveat})" if arm.spend_caveat else ""
        lines.append(f"- {arm.label}: spend {spend_str}{caveat}; yield {arm.yield_count:.1f}.")

    if spec.notes:
        lines.extend(["", "## Notes", "", spec.notes])

    lines.extend(["", "[Structured data](head_to_head_data.json), [Manifest](manifest.json).", ""])
    report_path = out_dir / "report.md"
    report_path.write_text("\n".join(lines), encoding="utf-8")
    return report_path


def write_head_to_head_report(
    spec: HeadToHeadSpec,
    out_dir: Path,
    *,
    overwrite: bool = False,
) -> Path:
    """Render all head-to-head A/B figures, structured data, Markdown report, and manifest."""
    dest = Path(out_dir)
    if dest.exists() and not overwrite:
        raise FileExistsError(f"Output directory already exists: {dest}")
    dest.mkdir(parents=True, exist_ok=True)

    rendered: list[Path] = []
    for svg_p, png_p in (
        render_head_to_head_summary(spec, dest / "head_to_head_summary.svg"),
        render_overlap_and_agreement(
            spec.overlap, spec.arm_a_label, spec.arm_b_label, dest / "overlap_agreement.svg"
        ),
        render_deterministic_checks(
            spec.deterministic_checks,
            spec.arm_a_label,
            spec.arm_b_label,
            dest / "deterministic_checks.svg",
        ),
        render_blinded_support(
            spec.blinded_support,
            spec.arm_a_label,
            spec.arm_b_label,
            dest / "blinded_support.svg",
        ),
        render_cost_vs_yield(spec.cost_yield, dest / "cost_vs_yield.svg"),
    ):
        rendered.extend([svg_p, png_p])

    data_path = dest / "head_to_head_data.json"
    data_path.write_text(
        json.dumps(_spec_to_json_dict(spec), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    report_path = _write_markdown_report(spec, dest)
    rendered.extend([data_path, report_path])

    manifest = {
        "schema_version": REPORT_SCHEMA,
        "rendering": renderer_versions(),
        "outputs": {
            p.name: sha256(p.read_bytes()).hexdigest()
            for p in sorted(rendered, key=lambda p: p.name)
        },
    }
    (dest / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return dest


__all__ = [
    "REPORT_SCHEMA",
    "ArmCostYield",
    "BlindedSupportStratum",
    "CheckPassRate",
    "HeadToHeadSpec",
    "OverlapMetrics",
    "render_blinded_support",
    "render_cost_vs_yield",
    "render_deterministic_checks",
    "render_head_to_head_summary",
    "render_overlap_and_agreement",
    "wilson_ci_95",
    "write_head_to_head_report",
]
