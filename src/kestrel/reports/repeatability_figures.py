"""Render SVG and PNG panels from the repeatability tables without an interactive backend."""

from __future__ import annotations

import math
import re
from hashlib import sha256
from pathlib import Path
from textwrap import fill

import numpy as np
from matplotlib.colors import ListedColormap
from matplotlib.figure import Figure
from matplotlib.ticker import PercentFormatter

from kestrel.reports.figures import (
    PNG_DPI as _PNG_DPI,
)
from kestrel.reports.figures import (
    STYLE,
    font_files,
    publication_style,
    renderer_versions,
    save_figure,
)

_CODES = {
    "available": "OK",
    "missing": "M",
    "missing_log": "L",
    "incomplete": "I",
    "ambiguous": "A",
    "skipped": "S",
}
_BLUE, _ORANGE, _GREY = "#0072B2", "#E69F00", "#E6E6E6"


def versions() -> dict:
    return {k: v for k, v in renderer_versions(dpi=_PNG_DPI).items() if k != "style_sha256"}


def _save(fig: Figure, path: Path) -> None:
    save_figure(fig, path, dpi=_PNG_DPI)


def _heatmap(path: Path, runs: list, pairs: list, metrics: dict) -> None:
    reps = [r["replicate"] for r in runs]
    index = {rep: i for i, rep in enumerate(reps)}
    n = len(reps)
    cols = min(4, len(metrics)) if n <= 6 else min(2, len(metrics))
    rows = math.ceil(len(metrics) / cols)
    panel_size = max(2.8, 0.38 * n + 1)
    fig = Figure(figsize=(panel_size * cols, panel_size * rows), layout="constrained")
    axes = list(fig.subplots(rows, cols, squeeze=False).flat)
    cmap = ListedColormap(["white", _GREY, _ORANGE, _BLUE])
    for ax, (key, title) in zip(axes, metrics.items(), strict=False):
        gray = np.zeros((n, n))
        annotations = {}
        for i, row in enumerate(runs):
            gray[i, i] = 1
            annotations[i, i] = _CODES[row["handoff_status"]]
        for pair in pairs:
            i, j = index[pair["left"]], index[pair["right"]]
            value = pair["agreement"][key]
            gray[i, j] = 1 if value is None else 3 if value else 2
            annotations[i, j] = "—" if value is None else "=" if value else "≠"
        edges = np.arange(n + 1) - 0.5
        ax.pcolormesh(edges, edges, gray, vmin=0, vmax=3, cmap=cmap)
        ax.set(ylim=(n - 0.5, -0.5), aspect="equal")
        for (i, j), text in annotations.items():
            ax.text(
                j,
                i,
                text,
                ha="center",
                va="center",
                color="white" if gray[i, j] == 3 else "#202020",
            )
        ax.set(
            xticks=range(n),
            yticks=range(n),
            xticklabels=reps,
            yticklabels=reps,
            xlabel="Attempt",
            ylabel="Attempt",
        )
        if len(metrics) > 1:
            ax.set_title(fill(title, 27))
        ax.set_xticks(np.arange(-0.5, n, 1), minor=True)
        ax.set_yticks(np.arange(-0.5, n, 1), minor=True)
        ax.grid(which="minor", color="#b5b5b5", linewidth=0.5)
        ax.tick_params(which="minor", bottom=False, left=False)
    for ax in axes[len(metrics) :]:
        ax.set_axis_off()
    save_figure(fig, path, dpi=_PNG_DPI)


def _frequency(path: Path, rows: list, metrics: dict) -> None:
    groups = {}
    for r in rows:
        groups.setdefault(r["set"], []).append(r)
    if not groups:
        fig = Figure(figsize=(5, 1.4))
        fig.text(0.5, 0.5, "No observed terms to plot. See the attempt table.", ha="center")
        save_figure(fig, path, dpi=_PNG_DPI)
        return
    names = [k for k in metrics if k in groups] + sorted(groups.keys() - metrics.keys())
    cols = min(2, len(names))
    columns = [names[i::cols] for i in range(cols)]
    terms_by_set = {k: [fill(r["term"], 37) for r in rr] for k, rr in groups.items()}
    heights = {
        k: 0.21 * sum(t.count("\n") + 1 for t in terms) + 0.62 for k, terms in terms_by_set.items()
    }
    height = max(sum(heights[k] for k in column) for column in columns)
    fig = Figure(figsize=(5.9 * cols, height + 0.45), layout="constrained")
    grid = fig.add_gridspec(1, cols)
    for i, column in enumerate(columns):
        ratios = [heights[k] for k in column]
        slack = height - sum(ratios)
        if slack > 0.01:
            ratios.append(slack)
        subgrid = grid[0, i].subgridspec(len(ratios), 1, height_ratios=ratios)
        for j, name in enumerate(column):
            ax = fig.add_subplot(subgrid[j, 0])
            rr, terms = groups[name], terms_by_set[name]
            widths = [t.count("\n") + 1 for t in terms]
            pos = np.cumsum(widths) - np.array(widths) / 2
            ax.barh(pos, [r["present"] / r["measured"] for r in rr], height=0.68, color=_BLUE)
            ax.set(
                yticks=pos,
                yticklabels=terms,
                ylim=(sum(widths) + 0.2, -0.2),
                xlim=(0, 1),
                xticks=[0, 0.25, 0.50, 0.75, 1],
                xlabel="Share of attempts with an observed set",
            )
            if len(names) > 1:
                ax.set_title(metrics.get(name, name))
            ax.xaxis.set_major_formatter(PercentFormatter(1, decimals=0))
            ax.tick_params(axis="y", length=0)
            ax.set_axisbelow(True)
            ax.grid(axis="x", color=_GREY)
    save_figure(fig, path, dpi=_PNG_DPI)


def case_slug(case: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", case.lower()).strip("-_")[:80]
    return slug if slug == case else f"{slug or 'case'}-{sha256(case.encode()).hexdigest()[:12]}"


def render(
    out: Path, runs: list, pairs: list, frequencies: list, summary: dict, metrics: dict
) -> dict[str, tuple[str, str]]:
    panels = {}
    with publication_style(style_path=STYLE):
        for case in summary:
            slug = case_slug(case)
            heat = f"pairwise-agreement--{slug}.svg"
            freq = f"term-frequency--{slug}.svg"
            if (out / heat).exists():
                raise ValueError(f"Figure filename collision for case {case!r}")
            _heatmap(
                out / heat,
                [r for r in runs if r["case"] == case],
                [p for p in pairs if p["case"] == case],
                metrics,
            )
            _frequency(out / freq, [r for r in frequencies if r["case"] == case], metrics)
            panels[case] = heat, freq
    return panels


__all__ = ["STYLE", "case_slug", "font_files", "render", "versions"]
