"""Figures for ``kestrel.model_comparison/v1``. Importing this module needs Matplotlib."""

from __future__ import annotations

import textwrap
from collections.abc import Callable
from pathlib import Path
from typing import Any

from matplotlib.figure import Figure as Canvas

from kestrel.reports.figures import DOUBLE_COLUMN_WIDTH, publication_style, save_figure
from kestrel.reports.model_comparison import (
    Arm,
    Figure,
    Measure,
    ModelComparison,
    arm_label,
    interval_text,
)

_INK = "#222222"
_MUTED = "#555555"
_GRID = "#DDDDDD"
_MARGIN = "#B2182B"
_ACCENT = "#0072B2"
# Okabe-Ito colors, each paired with its own marker so that no arm is told apart by color alone.
_SERIES = (
    ("#0072B2", "o"),
    ("#D55E00", "s"),
    ("#009E73", "^"),
    ("#CC79A7", "D"),
    ("#E69F00", "v"),
    ("#56B4E9", "P"),
)
#: Ends an interval at its value. The default cap would run past it, over a nearby margin.
_BUTT = {"solid_capstyle": "butt"}
#: Above this many cases, the per-case figure names no cases.
_NAMED_CASES = 60

Rendered = tuple[list[Figure], list[str]]


def _wrap(text: str, width: int) -> str:
    return "\n".join(textwrap.wrap(text, width)) or text


def _added(comparison: ModelComparison, measure: Measure, arm: Arm | None = None) -> str:
    """Name what is plotted, and the arm too when the figure shows only one."""
    versus = f"{arm.label} vs " if arm else "vs "
    return (
        _wrap(f"Added {measure.label}", 40)
        + "\n"
        + _wrap(versus + comparison.reference_arm.label, 40)
    )


def _named(comparison: ModelComparison, arm: Arm) -> str:
    size = f"\n{_wrap(arm.size, 28)}" if arm.size else ""
    return _wrap(arm_label(comparison, arm), 28) + size


def _others(comparison: ModelComparison) -> list[Arm]:
    """The arms with something to draw against the reference."""
    return [
        a
        for a in comparison.arms
        if a.id != comparison.reference and comparison.results[a.id].completed_cases
    ]


def _panels(fig: Any, comparison: ModelComparison, **share: Any) -> list[Any]:
    axes = fig.subplots(1, len(comparison.measures), squeeze=False, **share)[0]
    return list(axes)


def _width(comparison: ModelComparison) -> float:
    """Widen past the double column only when more than three measures need their own panel."""
    return DOUBLE_COLUMN_WIDTH * max(1.0, len(comparison.measures) / 3)


def _guides(ax: Any, comparison: ModelComparison, *, vertical: bool) -> None:
    line = ax.axvline if vertical else ax.axhline
    line(0, color=_INK, linewidth=0.8, zorder=1)
    if comparison.margin is not None:
        line(comparison.margin, color=_MARGIN, linewidth=1.0, linestyle=(0, (4, 2)), zorder=1)


def _guide_handles(comparison: ModelComparison) -> list[Any]:
    from matplotlib.lines import Line2D

    handles = [Line2D([], [], color=_INK, linewidth=0.8, label="Same as reference")]
    if comparison.margin is not None:
        handles.append(
            Line2D(
                [],
                [],
                color=_MARGIN,
                linewidth=1.0,
                linestyle=(0, (4, 2)),
                label=f"Margin {comparison.margin:g}",
            )
        )
    return handles


def _excess_figure(comparison: ModelComparison, out: Path) -> Rendered:
    arms = _others(comparison)
    height = max(2.0, 0.5 * len(arms) + 1.3)
    fig = Canvas(figsize=(_width(comparison), height), layout="constrained")
    for i, (ax, measure) in enumerate(
        zip(
            _panels(fig, comparison, sharex=True, sharey=True),
            comparison.measures,
            strict=True,
        )
    ):
        _guides(ax, comparison, vertical=True)
        for row, arm in enumerate(arms):
            got = comparison.results[arm.id].measures[measure.id]
            ax.plot(got.interval, (row, row), color=_ACCENT, linewidth=1.8, zorder=2, **_BUTT)
            ax.plot(got.excess, row, "o", color=_ACCENT, markersize=6, zorder=3)
        if i == 0:
            ax.set_yticks(range(len(arms)), [_named(comparison, a) for a in arms])
        ax.tick_params(axis="y", length=0)
        ax.set_ylim(len(arms) - 0.5, -0.5)
        ax.set_xlabel(_added(comparison, measure))
        ax.grid(axis="x", color=_GRID, linewidth=0.5)
        ax.set_axisbelow(True)
    fig.legend(handles=_guide_handles(comparison), loc="outside upper right", ncols=2, fontsize=8)
    save_figure(fig, out / "added_by_arm")
    margin = "" if comparison.margin is None else " The dashed line is the margin."
    caption = (
        f"Mean added value over {comparison.reference_arm.label} for each arm, one panel "
        f"per measure. {interval_text(comparison)}. The solid line at zero is the reference."
        f"{margin}"
    )
    return [Figure(stem="added_by_arm", caption=caption)], []


def _cost_figures(comparison: ModelComparison, out: Path) -> Rendered:
    arms = _others(comparison)
    costs = {a.id: comparison.results[a.id].cost_per_case_usd for a in comparison.arms}
    omissions = [
        f"{a.label} is not in the cost figure, because its cost is unknown for "
        f"{r.completed_cases - r.cost_known_cases} of its {r.completed_cases} completed cases."
        for a in (*arms, comparison.reference_arm)
        if costs[a.id] is None
        for r in (comparison.results[a.id],)
    ]
    priced = [a for a in arms if costs[a.id] is not None]
    if not priced:
        return [], [*omissions, "The cost figure was left out, because no arm has a known cost."]
    reference_cost = costs[comparison.reference]
    figures = []
    groups = [priced[i : i + len(_SERIES)] for i in range(0, len(priced), len(_SERIES))]
    highest = max(c for c in costs.values() if c is not None)
    for number, group in enumerate(groups, 1):
        stem = "added_by_cost" if len(groups) == 1 else f"added_by_cost_{number}"
        fig = Canvas(figsize=(_width(comparison), 3.7), layout="constrained")
        handles: list[Any] = []
        for i, (ax, measure) in enumerate(
            zip(
                _panels(fig, comparison, sharex=True, sharey=True),
                comparison.measures,
                strict=True,
            )
        ):
            _guides(ax, comparison, vertical=False)
            drawn = []
            if reference_cost is not None:
                drawn += ax.plot(
                    reference_cost,
                    0,
                    "*",
                    color=_INK,
                    markersize=10,
                    linestyle="none",
                    label=f"{comparison.reference_arm.label} (reference)",
                    zorder=3,
                )
            for arm, (color, marker) in zip(group, _SERIES, strict=False):
                got = comparison.results[arm.id].measures[measure.id]
                cost = costs[arm.id]
                ax.plot((cost, cost), got.interval, color=color, linewidth=1.5, zorder=2, **_BUTT)
                drawn += ax.plot(
                    cost,
                    got.excess,
                    marker,
                    color=color,
                    markersize=6.5,
                    markeredgecolor="white",
                    markeredgewidth=0.7,
                    linestyle="none",
                    label=arm_label(comparison, arm),
                    zorder=3,
                )
            ax.set_xlim(0, highest * 1.1 if highest else 1)
            ax.locator_params(axis="x", nbins=5)
            ax.set_ylabel(_added(comparison, measure))
            ax.tick_params(axis="y", labelleft=True)
            ax.grid(color=_GRID, linewidth=0.5)
            ax.set_axisbelow(True)
            if i == 0:
                handles = drawn
        fig.supxlabel(
            _wrap(f"Cost per case (USD), {comparison.cost_basis}", int(13 * fig.get_figwidth())),
            fontsize=9,
        )
        fig.legend(
            handles=[*handles, *_guide_handles(comparison)],
            loc="outside upper center",
            ncols=4,
            fontsize=8,
        )
        save_figure(fig, out / stem)
        figures.append(
            Figure(
                stem=stem,
                caption=(
                    "Mean cost per case against mean added value, one panel per measure. "
                    f"Vertical lines are the intervals. {interval_text(comparison)}. "
                    f"The cost basis is {comparison.cost_basis}. Costs carry no interval, "
                    "and an arm with an unknown cost is not drawn."
                ),
            )
        )
    return figures, omissions


def _case_figures(comparison: ModelComparison, out: Path) -> Rendered:
    arms = _others(comparison)
    every = [
        value
        for arm in arms
        for by_case in comparison.results[arm.id].case_excess.values()
        for value in by_case.values()
    ]
    bounds = [0.0, *every] + ([] if comparison.margin is None else [comparison.margin])
    pad = 0.05 * ((max(bounds) - min(bounds)) or 1)
    first = comparison.measures[0]
    figures = []
    for number, arm in enumerate(arms, 1):
        result = comparison.results[arm.id]
        order = sorted(result.case_excess[first.id], key=lambda c: result.case_excess[first.id][c])
        named = len(order) <= _NAMED_CASES
        height = 1.5 + (0.15 * len(order) if named else 4.5)
        fig = Canvas(figsize=(_width(comparison), height), layout="constrained")
        for i, (ax, measure) in enumerate(
            zip(
                _panels(fig, comparison, sharex=True, sharey=True),
                comparison.measures,
                strict=True,
            )
        ):
            _guides(ax, comparison, vertical=True)
            values = [result.case_excess[measure.id][case] for case in order]
            ax.hlines(range(len(order)), 0, values, color=_ACCENT, linewidth=0.8, alpha=0.6)
            ax.plot(values, range(len(order)), "o", color=_ACCENT, markersize=4, linestyle="none")
            ax.axvline(
                result.measures[measure.id].excess, color=_MUTED, linewidth=1.2, linestyle=":"
            )
            if i == 0:
                ax.set_yticks(range(len(order)) if named else [], order if named else [])
                ax.set_ylabel("Case" if named else "Case, ordered by added value")
            ax.tick_params(axis="y", length=0, labelsize=7)
            ax.set_ylim(-0.8, len(order) - 0.2)
            ax.set_xlim(min(bounds) - pad, max(bounds) + pad)
            ax.set_xlabel(_added(comparison, measure, arm))
            ax.grid(axis="x", color=_GRID, linewidth=0.5)
            ax.set_axisbelow(True)
        from matplotlib.lines import Line2D

        mean = Line2D([], [], color=_MUTED, linewidth=1.2, linestyle=":", label="Mean")
        fig.legend(
            handles=[*_guide_handles(comparison), mean],
            loc="outside upper right",
            ncols=3,
            fontsize=8,
        )
        stem = f"added_by_case_{number}"
        save_figure(fig, out / stem)
        unnamed = "" if named else " Case names and values are in comparison.json."
        figures.append(
            Figure(
                stem=stem,
                caption=(
                    f"Added value on each case for {arm_label(comparison, arm)}. Every panel "
                    f"lists the cases in order of added {first.label}. "
                    f"The dotted line is the mean. All arms use the same horizontal scale.{unnamed}"
                ),
            )
        )
    return figures, []


def _grid(
    ax: Any,
    rows: list[str],
    columns: list[str],
    cells: list[list[float | None]],
    top: float,
    digits: int,
) -> None:
    """Draw a table whose shade follows its number. A cell without a value stays blank."""
    from matplotlib.colors import LinearSegmentedColormap

    shades = LinearSegmentedColormap.from_list("blues", ["#F3F8FC", "#0B4F7D"])
    values = [[float("nan") if v is None else v for v in row] for row in cells]
    ax.pcolormesh(values, cmap=shades, vmin=0, vmax=top or 1, edgecolors="white", linewidth=1.5)
    for y, row in enumerate(cells):
        for x, value in enumerate(row):
            dark = value is not None and value > 0.5 * top
            ax.text(
                x + 0.5,
                y + 0.5,
                "none" if value is None else f"{value:.{digits}f}",
                ha="center",
                va="center",
                fontsize=8,
                color="white" if dark else _INK,
            )
    ax.set_yticks([i + 0.5 for i in range(len(rows))], rows)
    ax.set_xticks([i + 0.5 for i in range(len(columns))], columns)
    ax.tick_params(length=0, labelsize=8)
    ax.invert_yaxis()
    for spine in ax.spines.values():
        spine.set_visible(False)


def _difference_figure(comparison: ModelComparison, out: Path) -> Rendered:
    arms = [a for a in comparison.arms if a.differences]
    kinds = list(dict.fromkeys(k for a in arms if a.differences for k in a.differences.counts))
    if not kinds:
        return [], ["The difference figure was left out, because no difference counts were given."]
    cells: list[list[float | None]] = [
        [a.differences.counts.get(kind, 0) / a.differences.comparisons for kind in kinds]
        for a in arms
        if a.differences
    ]
    top = max(v for row in cells for v in row if v is not None)
    width = max(DOUBLE_COLUMN_WIDTH, 0.8 * len(kinds) + 1.8)
    fig = Canvas(figsize=(width, 0.36 * len(arms) + 1.0), layout="constrained")
    ax = fig.subplots()
    rows = [
        _wrap(
            arm_label(comparison, a) + (" (reference)" if a.id == comparison.reference else ""), 26
        )
        for a in arms
    ]
    _grid(ax, rows, [_wrap(k, 12) for k in kinds], cells, top, 2)
    ax.set_xlabel("Differences per pair compared, by kind")
    save_figure(fig, out / "differences_by_kind")
    caption = (
        "Differences from the reference by kind, divided by the number of result pairs compared, "
        "because arms can have different numbers of pairs. The reference row compares its own "
        "replicates. Darker cells hold larger numbers."
    )
    lacking = [
        f"{a.label} is not in the difference figure, because it has no difference counts."
        for a in comparison.arms
        if not a.differences
    ]
    return [Figure(stem="differences_by_kind", caption=caption)], lacking


def _breakdown_figure(comparison: ModelComparison, out: Path) -> Rendered:
    arms = [a for a in comparison.arms if a.breakdown]
    categories = list(dict.fromkeys(c for a in arms for c in a.breakdown or {}))
    if not categories:
        return [], ["The breakdown figure was left out, because no breakdown was given."]
    tables: list[list[list[float | None]]] = [
        [[(a.breakdown or {}).get(c, {}).get(m.id) for a in arms] for c in categories]
        for m in comparison.measures
    ]
    top = max((v for t in tables for row in t for v in row if v is not None), default=0)
    label_width = 0.075 * min(26, max(map(len, categories))) + 0.4
    width = max(
        _width(comparison), label_width + len(comparison.measures) * (0.8 * len(arms) + 0.2)
    )
    fig = Canvas(figsize=(width, 0.27 * len(categories) + 1.3), layout="constrained")
    for i, (ax, measure, cells) in enumerate(
        zip(_panels(fig, comparison), comparison.measures, tables, strict=True)
    ):
        rows = [_wrap(c, 26) for c in categories] if i == 0 else [""] * len(categories)
        _grid(ax, rows, [_wrap(a.label, 10) for a in arms], cells, top, 3)
        ax.set_xlabel(_wrap(measure.label, 34))
        if i == 0:
            ax.set_ylabel(comparison.breakdown_label)
    save_figure(fig, out / "breakdown")
    caption = (
        f"Value by {comparison.breakdown_label.lower()} and arm, one panel per measure. Darker "
        "cells hold larger numbers, and a cell marked none has no value."
    )
    return [Figure(stem="breakdown", caption=caption)], []


def render(comparison: ModelComparison, out: Path) -> Rendered:
    """Draw what ``comparison`` supports. Return the figures and why any were left out."""
    figures: list[Figure] = []
    omissions = [
        f"{a.label} is in no figure of added value, because it completed no case."
        for a in comparison.arms
        if not comparison.results[a.id].completed_cases
    ]
    renderers: list[Callable[[ModelComparison, Path], Rendered]] = []
    if _others(comparison):
        renderers += [_excess_figure, _cost_figures, _case_figures]
    renderers += [_difference_figure, _breakdown_figure]
    with publication_style():
        for renderer in renderers:
            drawn, left_out = renderer(comparison, out)
            figures += drawn
            omissions += left_out
    return figures, omissions
