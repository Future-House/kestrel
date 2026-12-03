"""Exercise shared tables and independent analytical and presentation revisions."""

import re
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree

import pytest


def test_study_revisions_share_pinned_tables(tmp_path):
    from kestrel.reports import study as reports

    root = tmp_path / "study"
    study = reports.Study(root, "Synthetic measurements")
    study.write_analysis(
        "measurements-v1",
        sources={},
        settings={"weighting": "one row per item"},
        views={name: ("Item", "Include all measured items.") for name in ("count", "rate")},
        build=lambda out: (out / "items.csv").write_text("item,count\na,2\n"),
    )
    table = ("measurements-v1", "items.csv")

    def present(name, revision, table, caption):
        def render(tables, out):
            assert tables[table].read_text().startswith("item,")
            (out / "chart.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
            (out / "chart.png").write_bytes(b"\x89PNG\r\n\x1a\n")

        return study.write_view(
            name,
            revision,
            analysis=table[0],
            tables=[table],
            renderer={"id": "fixture"},
            figures={"chart": caption},
            render=render,
        )

    count = present("count", "v1", table, "Count per item.")
    rate = present("rate", "v1", table, "Rate per item.")

    def snapshot(path):
        return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in path.rglob("*") if p.is_file()}

    analytical = snapshot(root / "analysis")
    original_views = snapshot(root / "views")
    markdown = (root / "report.md").read_text()
    assert "## count" in markdown and "## rate" in markdown
    assert "Item" in markdown and "Include all measured items." in markdown
    for view in (count, rate):
        relative = view.relative_to(root).as_posix()
        for artifact in ("chart.png", "chart.svg", "captions.md"):
            assert f"({relative}/{artifact})" in markdown
    assert list(root.rglob("items.csv")) == [root / "analysis/measurements-v1/items.csv"]
    assert markdown.count("(analysis/measurements-v1/items.csv)") == 2

    present("count", "v2", table, "Revised count caption.")
    assert snapshot(root / "analysis") == analytical
    assert all((p.read_bytes(), p.stat().st_mtime_ns) == data for p, data in original_views.items())
    with pytest.raises(FileExistsError):
        present("count", "v2", table, "Do not overwrite.")

    with pytest.raises(FileExistsError):
        study.write_analysis(
            table[0],
            sources={},
            settings={"weighting": "changed"},
            views={},
            build=lambda _: pytest.fail("An existing analysis must not run again"),
        )
    with pytest.raises(ValueError, match="SVG and PNG pairs"):
        study.write_view(
            "count",
            "missing-format",
            analysis=table[0],
            tables=[table],
            renderer={"id": "incomplete"},
            figures={"chart": "Missing PNG."},
            render=lambda _, out: (out / "chart.svg").write_text("<svg/>"),
        )
    assert not (root / "views/count/missing-format").exists()

    measurements = study.table(*table)
    study.write_analysis(
        "additional-metric-v1",
        sources={measurements: reports.digest(measurements)},
        settings={"metric": "size"},
        views={"size": ("Item", "Use measured items.")},
        build=lambda out: (out / "size.csv").write_text("item,size\na,1\n"),
    )
    present("size", "v1", ("additional-metric-v1", "size.csv"), "Size per item.")
    assert snapshot(root / "views/rate") == {
        p: v for p, v in original_views.items() if rate in p.parents
    }
    assert snapshot(root / "analysis/measurements-v1") == analytical
    assert all(
        (root / Path(link)).is_file()
        for link in re.findall(r"\]\(([^)]+)\)", (root / "report.md").read_text())
    )

    measurements.write_text("item,count\na,3\n")
    with pytest.raises(ValueError, match="Pinned file changed"):
        present("count", "v3", table, "Invalid table.")


def test_study_rejects_blank_captions_and_exposes_figure_metadata(tmp_path):
    from kestrel.reports import study as reports

    study = reports.Study(tmp_path / "study", "Caption checks")
    study.write_analysis(
        "base-v1",
        sources={},
        settings={"mode": "synthetic"},
        views={"summary": ("Item", "Include all measured items.")},
        build=lambda out: (out / "items.csv").write_text("item,value\na,1\n"),
    )
    ref = ("base-v1", "items.csv")

    def draw(_, out):
        (out / "panel.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        (out / "panel.png").write_bytes(b"\x89PNG\r\n\x1a\n")

    with pytest.raises(ValueError, match="non-blank caption"):
        study.write_view(
            "summary",
            "blank-caption",
            analysis="base-v1",
            tables=[ref],
            renderer={"id": "fixture"},
            figures={"panel": "   "},
            render=draw,
        )
    assert not (tmp_path / "study/views/summary/blank-caption").exists()

    with pytest.raises(ValueError, match="non-blank notes"):
        study.write_view(
            "summary",
            "blank-notes",
            analysis="base-v1",
            tables=[ref],
            renderer={"id": "fixture"},
            figures={},
            render=lambda *_: None,
            notes="  ",
        )
    assert not (tmp_path / "study/views/summary/blank-notes").exists()

    study.write_view(
        "summary",
        "v1",
        analysis="base-v1",
        tables=[ref],
        renderer={"id": "fixture"},
        figures={"panel": "Observed values per synthetic item."},
        render=draw,
    )
    meta = study.read_view("summary", "v1")
    assert meta["figures"] == ["panel"]
    assert meta["captions"] == {"panel": "Observed values per synthetic item."}
    assert meta["figure_files"] == {"panel": {"svg": "panel.svg", "png": "panel.png"}}


def test_public_figures_seam_determinism_and_geometry(tmp_path):
    pytest.importorskip("matplotlib")
    from matplotlib.figure import Figure
    from PIL import Image

    from kestrel.reports import figures

    assert figures.STYLE.is_file()
    versions = figures.renderer_versions()
    assert versions["png_dpi"] == figures.PNG_DPI
    assert versions["style_sha256"]

    width, height = figures.figure_size("grid_2x2")
    assert (width, height) == (7.2, 5.4)
    assert figures.figure_size("bars", rows=6)[0] == width

    def render_once(stem: Path):
        with figures.publication_style(rc={"svg.hashsalt": "synthetic-test"}):
            fig = Figure(figsize=figures.figure_size("grid_2x2"))
            ax = fig.subplots()
            ax.plot([1, 2, 3], [1, 4, 9])
            ax.set(xlabel="Step", ylabel="Value")
            return figures.save_figure(fig, stem)

    svg_a, png_a = render_once(tmp_path / "a")
    svg_b, png_b = render_once(tmp_path / "b")
    assert svg_a.read_bytes() == svg_b.read_bytes()
    assert png_a.read_bytes() == png_b.read_bytes()

    with Image.open(png_a) as img:
        assert img.size == (round(width * figures.PNG_DPI), round(height * figures.PNG_DPI))
    svg_root = ElementTree.parse(svg_a).getroot()
    assert svg_root.get("width") == f"{width * 72:g}pt"
    assert svg_root.get("height") == f"{height * 72:g}pt"


def test_study_report_example_runs_offline(tmp_path):
    pytest.importorskip("matplotlib")
    example = Path(__file__).resolve().parents[1] / "examples" / "study_report_example.py"
    out = tmp_path / "example-study"
    subprocess.run([sys.executable, str(example), str(out)], check=True)
    report = (out / "report.md").read_text(encoding="utf-8")
    assert "## latency-summary" in report
    assert "### v1" in report and "### v2" in report
    links = re.findall(r"\]\(([^)]+)\)", report)
    assert links and all((out / Path(link)).is_file() for link in links)
