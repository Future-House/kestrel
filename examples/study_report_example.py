"""Runnable offline synthetic example of Kestrel's multi-view study workflow.

Covers:
1. Analytical revision from raw source records (`Study.write_analysis`).
2. Removing the raw source to prove presentation reads only pinned tables.
3. Rendering paired deterministic SVG and PNG figures with `kestrel.reports.figures`.
4. Writing captions, manifests, and the root report (`Study.write_view`).
5. Publishing a presentation-only revision (`v2`) from the same pinned table.

Usage:
    python examples/study_report_example.py /tmp/synthetic-study
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from matplotlib.figure import Figure

from kestrel.reports.figures import (
    figure_size,
    publication_style,
    renderer_versions,
    save_figure,
)
from kestrel.reports.study import Study, digest


def _write_synthetic_observations(path: Path) -> None:
    records = [
        {"method": "baseline", "task": f"task-{i:02d}", "latency_s": latency, "usd": usd}
        for i, (latency, usd) in enumerate(
            [(12.0, 0.42), (18.5, 0.58), (15.2, 0.49), (22.0, 0.71)], 1
        )
    ] + [
        {"method": "revised", "task": f"task-{i:02d}", "latency_s": latency, "usd": usd}
        for i, (latency, usd) in enumerate(
            [(9.4, 0.31), (13.1, 0.44), (11.0, 0.37), (16.2, 0.52)], 1
        )
    ]
    path.write_text(json.dumps(records, indent=2) + "\n", encoding="utf-8")


def _derive_summary(source: Path, out: Path) -> None:
    rows = json.loads(source.read_text(encoding="utf-8"))
    by_method: dict[str, list[dict]] = {}
    for row in rows:
        by_method.setdefault(row["method"], []).append(row)
    with (out / "summary.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=["method", "n_tasks", "median_latency_s", "median_usd"]
        )
        writer.writeheader()
        for method, group in sorted(by_method.items()):
            writer.writerow(
                {
                    "method": method,
                    "n_tasks": len(group),
                    "median_latency_s": f"{median(r['latency_s'] for r in group):.2f}",
                    "median_usd": f"{median(r['usd'] for r in group):.2f}",
                }
            )


def _render_bars(table_path: Path, out: Path, *, accent: str) -> None:
    with table_path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    methods = [r["method"] for r in rows]
    latencies = [float(r["median_latency_s"]) for r in rows]
    with publication_style(rc={"svg.hashsalt": "synthetic-study-example"}):
        fig = Figure(figsize=figure_size("bars", rows=len(rows)), layout="constrained")
        ax = fig.subplots()
        ys = range(len(methods))
        ax.barh(ys, latencies, color=accent, height=0.55)
        ax.set(
            yticks=ys,
            yticklabels=methods,
            ylim=(len(methods) - 0.5, -0.5),
            xlabel="Median task latency (seconds)",
        )
        ax.grid(axis="x", color="#DDDDDD", linewidth=0.6)
        ax.set_axisbelow(True)
        save_figure(fig, out / "latency-bars")


def run_example(study_root: Path) -> Study:
    study = Study(study_root, "Synthetic benchmark study")

    # 1. Run analysis from raw records in a temporary directory, then discard raw inputs.
    with TemporaryDirectory() as raw_dir:
        raw_source = Path(raw_dir) / "observations.json"
        _write_synthetic_observations(raw_source)
        study.write_analysis(
            "summary-v1",
            sources={raw_source: digest(raw_source)},
            settings={"aggregation": "median per method across four synthetic tasks"},
            views={
                "latency-summary": (
                    "Method.",
                    "Include all synthetic tasks with recorded latency and USD.",
                )
            },
            build=lambda out: _derive_summary(raw_source, out),
        )

    # 2. Render v1 solely from the pinned analytical table.
    ref = ("summary-v1", "summary.csv")
    with study.table(*ref).open(encoding="utf-8", newline="") as stream:
        summary_rows = list(csv.DictReader(stream))
    counts = ", ".join(
        f"{r['method']} (n={r['n_tasks']}, median {r['median_latency_s']} s)" for r in summary_rows
    )
    identity = {**renderer_versions(), "example_sha256": digest(Path(__file__).resolve())}

    study.write_view(
        "latency-summary",
        "v1",
        analysis="summary-v1",
        tables=[ref],
        renderer=identity,
        figures={
            "latency-bars": f"Median synthetic task latency by method: {counts}.",
        },
        render=lambda tables, out: _render_bars(tables[ref], out, accent="#0072B2"),
    )

    # 3. Publish a presentation-only revision (v2) without rerunning the analysis.
    study.write_view(
        "latency-summary",
        "v2",
        analysis="summary-v1",
        tables=[ref],
        renderer={**identity, "palette": "vermilion"},
        figures={
            "latency-bars": (
                "Presentation revision using updated bar color. "
                f"Median synthetic task latency: {counts}."
            ),
        },
        render=lambda tables, out: _render_bars(tables[ref], out, accent="#D55E00"),
    )
    return study


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("Usage: python examples/study_report_example.py OUTPUT_DIR", file=sys.stderr)
        return 2
    study = run_example(Path(args[0]))
    v2 = study.read_view("latency-summary", "v2")
    print(f"Wrote {study.root / 'report.md'} with figures {v2['figures']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
