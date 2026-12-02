"""Exercise shared tables and independent analytical and presentation revisions."""

import re
from pathlib import Path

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
