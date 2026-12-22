"""Contract: per-case values in, checked results, honest verdicts and figures out."""

import importlib.util
import json
from hashlib import sha256
from pathlib import Path
from statistics import fmean

import pytest
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.reports.model_comparison import (
    Bootstrap,
    ModelComparison,
    bootstrap_interval,
    evaluate,
    load,
    render_markdown,
    write_report,
)

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "model-comparison"
CASES = [f"case-{i}" for i in range(6)]


def _arm(name, excess, *, cost=0.01, measures=("strict",), **more):
    return {
        "id": name,
        "label": name.title(),
        "cases": {
            case: {"values": {m: 0.02 + e for m in measures}, "cost_usd": cost}
            for case, e in zip(CASES, excess, strict=False)
        },
        **more,
    }


def _comparison(*arms, measures=("strict",), **more):
    return ModelComparison.model_validate(
        {
            "reference": "base",
            "cases": CASES,
            "measures": [{"id": m, "label": m} for m in measures],
            "margin": 0.05,
            "cost_basis": "list price",
            "arms": [_arm("base", [0] * 6, cost=0.05, measures=measures), *arms],
            **more,
        }
    )


NEAR = [0.0, 0.01, 0.02, 0.01, 0.0, 0.02]
FAR = [0.09, 0.1, 0.12, 0.08, 0.11, 0.1]
MIXED = [0.0, 0.0, 0.12, 0.02, 0.1, 0.06]


def test_the_three_verdicts_follow_the_interval_ends():
    results = evaluate(_comparison(_arm("near", NEAR), _arm("far", FAR), _arm("mixed", MIXED)))
    got = {name: r.measures["strict"] for name, r in results.results.items()}
    assert got["near"].verdict == "non_inferior" and got["near"].interval[1] < 0.05
    assert got["far"].verdict == "beyond_margin" and got["far"].interval[0] > 0.05
    assert got["mixed"].verdict == "inconclusive"
    assert got["mixed"].interval[0] < 0.05 < got["mixed"].interval[1]
    assert got["mixed"].excess == pytest.approx(fmean(MIXED))
    assert got["base"].verdict is None and got["base"].no_verdict_reason == "reference"


def test_the_interval_is_repeatable_and_follows_its_settings():
    default = bootstrap_interval(MIXED, Bootstrap())
    assert default == bootstrap_interval(MIXED, Bootstrap())
    wide = bootstrap_interval(MIXED, Bootstrap(ends=(0.01, 0.99)))
    assert wide[0] < default[0] and default[1] < wide[1]
    with pytest.raises(ValueError, match="ends"):
        Bootstrap(ends=(0.95, 0.05))


def test_a_missing_case_or_margin_withholds_the_verdict():
    short = _arm("short", NEAR[:5], missing={"case-5": "not_run"})
    result = evaluate(_comparison(short)).results["short"]
    assert result.missing_cases == ["case-5"]
    assert result.measures["strict"].verdict is None
    assert "missing" in result.measures["strict"].no_verdict_reason
    assert result.measures["strict"].excess == pytest.approx(fmean(NEAR[:5]))

    text = render_markdown(evaluate(_comparison(_arm("near", NEAR), margin=None)))
    assert "no arm has a verdict" in text and "Non-inferior" not in text


def test_disagreeing_measures_keep_their_own_verdicts():
    arm = _arm("split", NEAR, measures=("strict", "meaning"))
    for case, excess in zip(CASES, FAR, strict=True):
        arm["cases"][case]["values"]["meaning"] = 0.02 + excess
    done = evaluate(_comparison(arm, measures=("strict", "meaning")))
    got = done.results["split"].measures
    assert (got["strict"].verdict, got["meaning"].verdict) == ("non_inferior", "beyond_margin")


def test_a_partly_unknown_cost_is_unknown():
    arm = _arm("near", NEAR)
    arm["cases"]["case-2"]["cost_usd"] = None
    done = evaluate(_comparison(arm))
    assert done.results["near"].cost_per_case_usd is None
    assert done.results["near"].cost_known_cases == 5
    assert "| Near | unknown | 5 of 6 |" in render_markdown(done)


@pytest.mark.parametrize(
    "reported",
    [
        {"measures": {"strict": {"excess": 0.02}}},
        {"measures": {"strict": {"interval": [0.0, 0.03]}}},
        {"measures": {"strict": {"non_inferior": False}}},
        {"cost_per_case_usd": 0.02},
    ],
)
def test_a_source_that_disagrees_stops_the_report(tmp_path, reported):
    comparison = _comparison(_arm("near", NEAR, reported=reported))
    with pytest.raises(ValueError, match="source disagrees"):
        write_report(comparison, tmp_path / "out", render_figures=False)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"reference": "absent"}, "not one of the arms"),
        ({"cost_basis": None}, "cost_basis is required"),
        ({"cases": CASES[:5]}, "outside `cases`"),
        ({"cases": [*CASES, "extra"]}, "the reference lacks"),
    ],
)
def test_inconsistent_input_is_refused(change, message):
    with pytest.raises(ValueError, match=message):
        _comparison(_arm("near", NEAR), **change)


def test_a_saved_comparison_renders_again_and_an_edited_one_does_not(tmp_path):
    source = tmp_path / "in.json"
    source.write_text(_comparison(_arm("near", NEAR)).model_dump_json())
    write_report(load(source), tmp_path / "one", render_figures=False)
    saved = tmp_path / "one" / "comparison.json"
    write_report(load(saved), tmp_path / "two", render_figures=False)
    again = json.loads((tmp_path / "two" / "comparison.json").read_text())
    assert again["source"]["derived_from"]["sha256"] == sha256(source.read_bytes()).hexdigest()

    edited = json.loads(saved.read_text())
    edited["results"]["near"]["measures"]["strict"]["verdict"] = "beyond_margin"
    saved.write_text(json.dumps(edited))
    with pytest.raises(ValueError, match="saved results disagree"):
        write_report(load(saved), tmp_path / "three", render_figures=False)


def test_the_example_writes_checked_figures_and_names_what_it_leaves_out(tmp_path):
    pytest.importorskip("matplotlib")
    from PIL import Image

    out = tmp_path / "out"
    source = EXAMPLES / "synthetic.json"
    result = CliRunner().invoke(app, ["compare-models", "--input", str(source), "--out", str(out)])
    assert result.exit_code == 0, result.output
    written = json.loads((out / "comparison.json").read_text())
    assert written["source"]["sha256"] == sha256(source.read_bytes()).hexdigest()
    assert written["outputs"].keys() == {p.name for p in out.iterdir()} - {"comparison.json"}
    for name, digest in written["outputs"].items():
        assert sha256((out / name).read_bytes()).hexdigest() == digest
    stems = [figure["stem"] for figure in written["figures"]]
    assert stems == [
        "added_by_arm",
        "added_by_cost",
        "added_by_case_1",
        "added_by_case_2",
        "added_by_case_3",
        "differences_by_kind",
    ]
    for stem in stems:
        with Image.open(out / f"{stem}.png") as image:
            assert image.width >= 1000
        svg = (out / f"{stem}.svg").read_text()
        assert "Synthetic model comparison" not in svg
        assert not set("·•") & set(svg)
    cost = (out / "added_by_cost.svg").read_text()
    assert "Small model" not in cost and "Medium model" in cost
    assert "synthetic list price" in cost
    report = (out / "report.md").read_text()
    assert "Small model is not in the cost figure" in report
    assert "breakdown figure was left out" in report
    assert "not an error rate" in report and "confidence interval" not in report
    assert "one-sided 95% bound" in report

    again = CliRunner().invoke(app, ["compare-models", "--input", str(source), "--out", str(out)])
    assert again.exit_code == 1 and "already exists" in again.output


def test_many_arms_a_breakdown_and_an_arm_without_cases_are_drawn_or_named(tmp_path):
    pytest.importorskip("matplotlib")
    arms = [
        _arm(f"arm{i}", MIXED, breakdown={"Age": {"strict": 0.1 * i}, "Sex": {"strict": 0.0}})
        for i in range(8)
    ]
    write_report(_comparison(*arms, _arm("empty", [])), tmp_path / "out")
    written = json.loads((tmp_path / "out" / "comparison.json").read_text())
    stems = {figure["stem"] for figure in written["figures"]}
    assert {"added_by_cost_1", "added_by_cost_2", "breakdown"} <= stems
    assert "differences_by_kind" not in stems
    assert any(o.startswith("Empty is in no figure of added value") for o in written["omissions"])
    assert any("difference figure was left out" in o for o in written["omissions"])
    assert "No verdict: no completed case" in (tmp_path / "out" / "report.md").read_text()


def _seqforge(judge=True):
    """A synthetic file in the shape ``seqforge study compare`` writes."""
    settings = Bootstrap()
    measures = ["strict", "meaning"] if judge else ["strict"]
    arms = {}
    for name, excess in (("base", [0.0] * 6), ("near", NEAR)):
        rows = {
            case: {
                "endings": ["settled", "settled"],
                "first_cost_usd": [0.01, 0.03],
                "factor_disagreement": 0.0,
                **{m: 0.02 + e for m in measures},
            }
            for case, e in zip(CASES, excess, strict=True)
        }
        gaps = [row["strict"] - 0.02 for row in rows.values()]
        interval = bootstrap_interval(gaps, settings)
        said = {
            "disagreement": fmean(row["strict"] for row in rows.values()),
            "excess": fmean(gaps),
            "excess_interval": list(interval),
            "repeat_disagreement": 0.02,
            **({} if name == "base" else {"non_inferior": interval[1] < 0.05}),
        }
        arms[name] = {
            "models": {"writer": f"example/{name}"},
            "passes": [[{"label": "one"}], [{"label": "two"}]],
            "missing": {"case-9": ["settled", "not_run"]},
            "studies": rows,
            "first_cost_usd_per_study": 0.02,
            "factor_disagreement": 0.0,
            "differences": {"gap": 12},
            **{m: said for m in measures},
        }
    file = {
        "reference": "base",
        "labels": ["age"],
        "studies": CASES,
        "margin": 0.05,
        "bootstrap": {"draws": 10_000, "seed": 0, "ends": [0.05, 0.95]},
        "arms": arms,
    }
    return file | ({"judge": {"model": "example/judge"}} if judge else {})


@pytest.fixture
def importer():
    spec = importlib.util.spec_from_file_location(
        "seqforge_compare", EXAMPLES / "seqforge_compare.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.read


def test_the_seqforge_importer_reads_with_and_without_a_judge(importer):
    both = evaluate(importer(json.dumps(_seqforge()).encode()))
    assert [m.id for m in both.measures] == ["strict", "meaning"]
    pairs = {arm.id: arm.differences.comparisons for arm in both.arms}
    assert pairs == {"base": 6, "near": 24}
    assert [arm.label for arm in both.arms] == ["base", "near"]
    assert "outside the comparison" in render_markdown(both)

    alone = importer(json.dumps(_seqforge(judge=False)).encode())
    assert [m.id for m in alone.measures] == ["strict"]
    assert any("No judge ran" in note for note in alone.notes)

    file = _seqforge()
    del file["arms"]["near"]["meaning"]
    with pytest.raises(ValueError, match="only some arms"):
        importer(json.dumps(file).encode())


def test_the_command_loads_the_importer_and_reports_a_mismatch(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(EXAMPLES))
    file = _seqforge()
    source = tmp_path / "compare.json"
    source.write_text(json.dumps(file))
    base = ["compare-models", "--input", str(source), "--no-figures"]
    named = [*base, "--importer", "seqforge_compare:read"]
    good = CliRunner().invoke(app, [*named, "--out", str(tmp_path / "good")])
    assert good.exit_code == 0, good.output
    assert {p.name for p in (tmp_path / "good").iterdir()} == {"comparison.json", "report.md"}

    file["arms"]["near"]["studies"]["case-3"]["strict"] += 0.01
    source.write_text(json.dumps(file))
    bad = CliRunner().invoke(app, [*named, "--out", str(tmp_path / "bad")])
    assert bad.exit_code == 1 and "source disagrees" in bad.output
    assert not (tmp_path / "bad").exists()

    raw = CliRunner().invoke(app, [*base, "--out", str(tmp_path / "raw")])
    assert raw.exit_code == 1 and "Extra inputs" in raw.output
    absent = CliRunner().invoke(
        app, [*base, "--importer", "no_such_module:read", "--out", str(tmp_path / "raw")]
    )
    assert absent.exit_code == 1 and "no_such_module" in absent.output
