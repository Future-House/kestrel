"""Compare any number of arms with one reference on shared cases, against a margin.

Schema: ``kestrel.model_comparison/v1``.

Each arm supplies one value per case and measure, and lower is better. An arm's excess on a case is
its value minus the reference's, and its mean excess is taken over the cases both completed. The
interval draws whole cases again with replacement, because observations within a case are related.

Kestrel computes every result from the per-case values. Results that the source also reports are
compared with the computed ones, and a mismatch raises ``ValueError``.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from random import Random
from statistics import fmean
from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from kestrel.callables import load_python_callable
from kestrel.models.common import StrictModel

SCHEMA_VERSION = "kestrel.model_comparison/v1"
#: Largest absolute difference between a reported and a computed number that counts as equal.
TOLERANCE = 1e-9

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")]
Text = Annotated[str, Field(min_length=1)]
Number = Annotated[float, Field(allow_inf_nan=False)]
Cost = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Verdict = Literal["non_inferior", "beyond_margin", "inconclusive"]


class Measure(StrictModel):
    """A quantity recorded for every completed case. Lower is better."""

    id: Identifier
    label: Text


class Bootstrap(StrictModel):
    """How cases are drawn again, and which quantiles of the drawn means bound the interval."""

    draws: int = Field(default=10_000, ge=1)
    seed: int = 0
    ends: tuple[float, float] = (0.05, 0.95)

    @model_validator(mode="after")
    def _ordered_ends(self) -> Bootstrap:
        if not 0 < self.ends[0] < self.ends[1] < 1:
            raise ValueError("bootstrap ends must satisfy 0 < lower < upper < 1")
        return self


class CaseResult(StrictModel):
    """One arm's result on one case, averaged over its replicates."""

    values: dict[Identifier, Number]
    cost_usd: Cost | None = Field(default=None, description="Null when the cost is unknown.")


class DifferenceCounts(StrictModel):
    """Differences from the reference by kind, pooled over ``comparisons`` pairs of results."""

    counts: dict[Text, Annotated[int, Field(ge=0)]]
    comparisons: int = Field(ge=1)


class ReportedMeasure(StrictModel):
    """Results the source computed itself, kept to check against Kestrel's."""

    value: Number | None = None
    excess: Number | None = None
    interval: tuple[Number, Number] | None = None
    non_inferior: bool | None = None


class Reported(StrictModel):
    measures: dict[Identifier, ReportedMeasure] = Field(default_factory=dict)
    cost_per_case_usd: Cost | None = None


class Arm(StrictModel):
    id: Identifier
    label: Text
    models: dict[str, str] = Field(default_factory=dict, description="Model by role.")
    size: Text | None = Field(default=None, description="Published parameter count, if any.")
    replicates: int | None = Field(default=None, ge=1)
    cases: dict[Text, CaseResult]
    missing: dict[Text, str] = Field(
        default_factory=dict, description="Why a case has no result, by case."
    )
    replicate_noise: dict[Identifier, Number | None] = Field(
        default_factory=dict, description="Mean value between the arm's own replicates, by measure."
    )
    differences: DifferenceCounts | None = None
    breakdown: dict[Text, dict[Identifier, Number]] | None = Field(
        default=None, description="Value by category, then measure."
    )
    reported: Reported | None = None


class MeasureResult(StrictModel):
    value: float
    excess: float = Field(description="Added value over the reference.")
    interval: tuple[float, float]
    verdict: Verdict | None
    no_verdict_reason: str | None = None


class ArmResult(StrictModel):
    completed_cases: int
    missing_cases: list[str]
    cost_per_case_usd: float | None
    cost_known_cases: int
    case_excess: dict[str, dict[str, float]] = Field(description="By measure, then case.")
    measures: dict[str, MeasureResult]


class Source(StrictModel):
    file: str
    sha256: str
    importer: str | None = None
    derived_from: Source | None = None


class Figure(StrictModel):
    stem: str
    caption: str


class ModelComparison(StrictModel):
    """The comparison to report. A written ``comparison.json`` also holds the fields under it."""

    schema_version: Literal["kestrel.model_comparison/v1"] = SCHEMA_VERSION
    title: Text = "Model comparison"
    reference: Identifier
    cases: list[Text] = Field(min_length=1, description="The resampling units, in order.")
    measures: list[Measure] = Field(min_length=1)
    margin: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None
    bootstrap: Bootstrap = Field(default_factory=Bootstrap)
    cost_basis: Text | None = Field(default=None, description="What the recorded cost includes.")
    breakdown_label: Text = "Category"
    arms: list[Arm] = Field(min_length=2)
    notes: list[Text] = Field(default_factory=list)

    # Written by Kestrel.
    source: Source | None = None
    results: dict[str, ArmResult] = Field(default_factory=dict)
    figures: list[Figure] = Field(default_factory=list)
    omissions: list[str] = Field(default_factory=list)
    rendering: dict[str, Any] = Field(default_factory=dict)
    outputs: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _consistent(self) -> ModelComparison:
        for name, ids in (
            ("cases", self.cases),
            ("measures", [m.id for m in self.measures]),
            ("arms", [a.id for a in self.arms]),
        ):
            if len(set(ids)) != len(ids):
                raise ValueError(f"{name} must be unique")
        if self.reference not in {a.id for a in self.arms}:
            raise ValueError(f"reference {self.reference!r} is not one of the arms")
        cases, measures = set(self.cases), {m.id for m in self.measures}
        for arm in self.arms:
            if extra := arm.cases.keys() - cases:
                raise ValueError(f"arm {arm.id!r} has cases outside `cases`: {sorted(extra)}")
            if both := arm.cases.keys() & arm.missing.keys():
                raise ValueError(f"arm {arm.id!r} has cases both present and missing: {both}")
            for case, result in arm.cases.items():
                if result.values.keys() != measures:
                    raise ValueError(
                        f"arm {arm.id!r}, case {case!r}: values must cover {sorted(measures)}"
                    )
                if result.cost_usd is not None and self.cost_basis is None:
                    raise ValueError("cost_basis is required when a cost is given")
            named = [arm.replicate_noise, *(arm.breakdown or {}).values()]
            if arm.reported is not None:
                named.append(arm.reported.measures)
            if any(keys.keys() - measures for keys in named):
                raise ValueError(f"arm {arm.id!r} names a measure that is not declared")
        if absent := cases - self.reference_arm.cases.keys():
            raise ValueError(f"the reference lacks cases: {sorted(absent)}")
        return self

    @property
    def reference_arm(self) -> Arm:
        return next(a for a in self.arms if a.id == self.reference)


#: Reads a source file's bytes into a comparison.
Importer = Callable[[bytes], ModelComparison]


def bootstrap_interval(values: list[float], settings: Bootstrap) -> tuple[float, float]:
    """Return the two ``settings.ends`` quantiles of the mean when ``values`` are drawn again."""
    draw = Random(settings.seed)
    means = sorted(fmean(draw.choices(values, k=len(values))) for _ in range(settings.draws))
    last = settings.draws - 1
    low, high = (means[min(last, int(end * settings.draws))] for end in settings.ends)
    return low, high


def _verdict(interval: tuple[float, float], margin: float) -> Verdict:
    if interval[1] < margin:
        return "non_inferior"
    return "beyond_margin" if interval[0] > margin else "inconclusive"


def _arm_result(comparison: ModelComparison, arm: Arm) -> ArmResult:
    reference = comparison.reference_arm
    done = [case for case in comparison.cases if case in arm.cases]
    missing = [case for case in comparison.cases if case not in arm.cases]
    costs = [c for case in done if (c := arm.cases[case].cost_usd) is not None]
    why = None
    if arm is reference:
        why = "reference"
    elif comparison.margin is None:
        why = "no margin was given"
    elif missing:
        why = f"{len(missing)} of {len(comparison.cases)} cases are missing"
    elif len(done) < 2:
        why = "one case gives no interval"
    excess: dict[str, dict[str, float]] = {}
    measures: dict[str, MeasureResult] = {}
    for measure in (m.id for m in comparison.measures) if done else ():
        values = [arm.cases[case].values[measure] for case in done]
        by_case = {
            case: value - reference.cases[case].values[measure]
            for case, value in zip(done, values, strict=True)
        }
        interval = bootstrap_interval(list(by_case.values()), comparison.bootstrap)
        excess[measure] = by_case
        measures[measure] = MeasureResult(
            value=fmean(values),
            excess=fmean(by_case.values()),
            interval=interval,
            verdict=None
            if why or comparison.margin is None
            else _verdict(interval, comparison.margin),
            no_verdict_reason=why,
        )
    return ArmResult(
        completed_cases=len(done),
        missing_cases=missing,
        # A mean over the known costs alone would understate or overstate the arm's cost.
        cost_per_case_usd=fmean(costs) if costs and len(costs) == len(done) else None,
        cost_known_cases=len(costs),
        case_excess=excess,
        measures=measures,
    )


def _check_reported(comparison: ModelComparison, results: dict[str, ArmResult]) -> None:
    """Raise ``ValueError`` naming each number the source reports that Kestrel does not get."""
    wrong: list[str] = []

    def check(what: str, reported: float | None, computed: float | None) -> None:
        if reported is None:
            return
        if computed is None or not math.isclose(reported, computed, rel_tol=0, abs_tol=TOLERANCE):
            wrong.append(f"{what}: source reports {reported}, Kestrel computes {computed}")

    for arm in comparison.arms:
        if arm.reported is None:
            continue
        ours = results[arm.id]
        check(f"{arm.id} cost per case", arm.reported.cost_per_case_usd, ours.cost_per_case_usd)
        for measure, said in arm.reported.measures.items():
            got = ours.measures.get(measure)
            name = f"{arm.id} {measure}"
            check(f"{name} value", said.value, got and got.value)
            check(f"{name} excess", said.excess, got and got.excess)
            for i, end in enumerate(("lower", "upper")):
                check(
                    f"{name} {end} end",
                    said.interval[i] if said.interval else None,
                    got.interval[i] if got else None,
                )
            if said.non_inferior is not None:
                whole = got is not None and not ours.missing_cases
                below = (
                    got.interval[1] < comparison.margin
                    if got and whole and comparison.margin is not None
                    else None
                )
                if said.non_inferior != below:
                    wrong.append(
                        f"{name} non_inferior: source reports {said.non_inferior}, "
                        f"Kestrel computes {below}"
                    )
    if wrong:
        raise ValueError("The source disagrees with the recomputed results. " + "; ".join(wrong))


def _check_saved(saved: dict[str, ArmResult], results: dict[str, ArmResult]) -> None:
    """Raise when a re-rendered ``comparison.json`` holds results its own values do not give."""

    def same(a: Any, b: Any) -> bool:
        if isinstance(a, dict) and isinstance(b, dict):
            return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
        if isinstance(a, list | tuple) and isinstance(b, list | tuple):
            return len(a) == len(b) and all(map(same, a, b))
        if isinstance(a, float) and isinstance(b, float):
            return math.isclose(a, b, rel_tol=0, abs_tol=TOLERANCE)
        return a == b

    wrong = [
        arm
        for arm in sorted(saved.keys() | results.keys())
        if arm not in saved
        or arm not in results
        or not same(saved[arm].model_dump(), results[arm].model_dump())
    ]
    if wrong:
        raise ValueError(f"The saved results disagree with the recomputed ones for: {wrong}")


def evaluate(comparison: ModelComparison) -> ModelComparison:
    """Return ``comparison`` with computed results, checked against any the source reports."""
    results = {arm.id: _arm_result(comparison, arm) for arm in comparison.arms}
    _check_reported(comparison, results)
    if comparison.results:
        _check_saved(comparison.results, results)
    return comparison.model_copy(update={"results": results})


def load(path: Path, importer: str | None = None) -> ModelComparison:
    """Read a comparison, through trusted ``MODULE:ATTRIBUTE`` importer code when named."""
    raw = path.read_bytes()
    if importer is None:
        comparison = ModelComparison.model_validate_json(raw)
    else:
        read: Importer = load_python_callable(f"python:{importer}", label="importer")
        comparison = read(raw)
        if not isinstance(comparison, ModelComparison):
            raise ValueError("the importer must return a ModelComparison")
    source = Source(
        file=path.name,
        sha256=sha256(raw).hexdigest(),
        importer=importer,
        derived_from=comparison.source,
    )
    return comparison.model_copy(update={"source": source})


def arm_label(comparison: ModelComparison, arm: Arm) -> str:
    """Name an arm, with its case count when it lacks some."""
    result = comparison.results[arm.id]
    if not result.missing_cases:
        return arm.label
    return f"{arm.label} ({result.completed_cases} of {len(comparison.cases)} cases)"


def interval_text(comparison: ModelComparison) -> str:
    """Say what the interval is, without calling it a two-sided confidence interval."""
    low, high = (f"{100 * end:.4g}%" for end in comparison.bootstrap.ends)
    return (
        f"The interval runs from the {low} to the {high} quantile of the mean added value over "
        f"{comparison.bootstrap.draws:,} redraws of whole cases (seed {comparison.bootstrap.seed}),"
        f" so its upper end is a one-sided {high} bound"
    )


def _cell(text: object) -> str:
    return " ".join(str(text).replace("|", "\\|").split())


def _table(header: list[str], rows: list[list[object]]) -> list[str]:
    lines = [header, ["---"] * len(header), *rows]
    return ["| " + " | ".join(_cell(cell) for cell in line) + " |" for line in lines] + [""]


_VERDICTS = {
    "non_inferior": "Non-inferior",
    "beyond_margin": "Beyond the margin",
    "inconclusive": "Inconclusive",
}


def render_markdown(comparison: ModelComparison) -> str:
    """Render the report, with every measure of an arm side by side."""
    reference = comparison.reference_arm
    lines = [
        f"# {_cell(comparison.title)}",
        "",
        f"This report compares {len(comparison.arms) - 1} arm(s) with the reference "
        f"{reference.label} on {len(comparison.cases)} cases. Lower values are better. A value is "
        "a distance from the reference arm's results. The reference is an arm of this comparison, "
        "so disagreement with it is not an error rate.",
        "",
        f"Added value is an arm's value minus the reference's own value on the same case. The "
        "reference's own value is how far its repeated runs differ from each other, "
        "where the source measures it that way. "
        f"{interval_text(comparison)}.",
        "",
    ]
    if comparison.margin is None:
        lines += ["No margin was given, so no arm has a verdict.", ""]
    else:
        lines += [
            f"The margin is {comparison.margin:g}. An arm is non-inferior when the upper end is "
            "below the margin and beyond the margin when the lower end is above it. Otherwise the "
            "comparison is inconclusive. An arm that lacks a case has no verdict, because the cases"
            " it completed may be the easier ones.",
            "",
        ]
    lines += ["## Results by arm and measure", ""]
    rows: list[list[object]] = []
    for arm in comparison.arms:
        result = comparison.results[arm.id]
        for measure in comparison.measures:
            got = result.measures.get(measure.id)
            noise = arm.replicate_noise.get(measure.id)
            row: list[object] = [
                arm.label,
                measure.label,
                f"{result.completed_cases} of {len(comparison.cases)}",
            ]
            shown = "unknown" if noise is None else f"{noise:.4f}"
            if got is None:
                row += ["no completed case", "", "", shown, "No verdict: no completed case"]
            elif arm is reference:
                row += [f"{got.value:.4f}", "", "", shown, "Reference"]
            else:
                row += [
                    f"{got.value:.4f}",
                    f"{got.excess:.4f}",
                    f"{got.interval[0]:.4f} to {got.interval[1]:.4f}",
                    shown,
                    _VERDICTS[got.verdict]
                    if got.verdict
                    else f"No verdict: {got.no_verdict_reason}",
                ]
            rows.append(row)
    lines += _table(
        ["Arm", "Measure", "Cases", "Value", "Added", "Interval", "Replicate noise", "Verdict"],
        rows,
    )
    lines += [
        "Replicate noise is the mean value between an arm's own replicates. Measures can give "
        "different verdicts, and this report does not combine them.",
        "",
        "## Cost",
        "",
        f"Cost basis: {comparison.cost_basis or 'not given'}.",
        "",
    ]
    rows = []
    for arm in comparison.arms:
        result = comparison.results[arm.id]
        cost = result.cost_per_case_usd
        rows.append(
            [
                arm.label,
                "unknown" if cost is None else f"${cost:.4f}",
                f"{result.cost_known_cases} of {result.completed_cases}",
                "unknown" if arm.replicates is None else arm.replicates,
                arm.size or "not given",
                ", ".join(f"{role}: {model}" for role, model in sorted(arm.models.items()))
                or "not given",
            ]
        )
    lines += _table(
        [
            "Arm",
            "Cost per case",
            "Completed cases with a known cost",
            "Replicates",
            "Parameters",
            "Models",
        ],
        rows,
    )
    rows = [
        [arm.label, case, arm.missing.get(case, "no result recorded")]
        for arm in comparison.arms
        for case in dict.fromkeys([*comparison.results[arm.id].missing_cases, *arm.missing])
    ]
    if rows:
        lines += ["## Missing cases", ""]
        lines += _table(["Arm", "Case", "Reason"], rows)
        if any(case not in comparison.cases for arm in comparison.arms for case in arm.missing):
            lines += ["A missing case that the reference also lacks is outside the comparison.", ""]
    if any(arm.differences for arm in comparison.arms):
        kinds = list(
            dict.fromkeys(k for a in comparison.arms if a.differences for k in a.differences.counts)
        )
        lines += ["## Differences by kind", ""]
        lines += _table(
            ["Arm", "Pairs compared", *kinds],
            [
                [
                    a.label,
                    a.differences.comparisons,
                    *(a.differences.counts.get(kind, 0) for kind in kinds),
                ]
                for a in comparison.arms
                if a.differences
            ],
        )
        lines += [
            "These are counts pooled over the pairs compared. Arms can have different numbers of "
            "pairs, so compare counts per pair.",
            "",
        ]
    if comparison.figures:
        lines += ["## Figures", ""]
        for figure in comparison.figures:
            lines += [f"![{figure.stem}]({figure.stem}.png)", "", figure.caption, ""]
    if comparison.omissions:
        lines += ["## Not shown", "", *(f"- {_cell(o)}" for o in comparison.omissions), ""]
    if comparison.notes:
        lines += ["## Notes from the source", "", *(f"- {_cell(n)}" for n in comparison.notes), ""]
    if (source := comparison.source) is not None:
        lines += ["## Provenance", ""]
        while source is not None:
            via = f", read by `{source.importer}`" if source.importer else ""
            lines += [f"- Input `{source.file}`, SHA-256 `{source.sha256}`{via}"]
            source = source.derived_from
        lines += [""]
    return "\n".join(lines)


def write_report(comparison: ModelComparison, out: Path, *, render_figures: bool = True) -> Path:
    """Write ``comparison.json``, ``report.md`` and the figures to a new directory."""
    if out.exists() or out.is_symlink():
        raise FileExistsError(f"Output directory already exists: {out}")
    comparison = evaluate(comparison)
    rendering: dict[str, Any] = {}
    figures: list[Figure] = []
    omissions = ["Figures were not requested."]
    if render_figures:
        # Imported first, so that a missing Matplotlib leaves no partial output directory.
        from kestrel.reports.figures import renderer_versions
        from kestrel.reports.model_comparison_figures import render

        rendering = renderer_versions()
        out.mkdir(parents=True)
        figures, omissions = render(comparison, out)
    else:
        out.mkdir(parents=True)
    comparison = comparison.model_copy(
        update={
            "figures": figures,
            "omissions": omissions,
            "rendering": rendering,
            "outputs": {},
        }
    )
    (out / "report.md").write_text(render_markdown(comparison), encoding="utf-8")
    names = ["report.md", *(f"{f.stem}.{ext}" for f in figures for ext in ("svg", "png"))]
    outputs = {name: sha256((out / name).read_bytes()).hexdigest() for name in names}
    written = comparison.model_copy(update={"outputs": outputs}).model_dump(mode="json")
    (out / "comparison.json").write_text(json.dumps(written, indent=2) + "\n", encoding="utf-8")
    return out


def report(
    input_path: Path, out: Path, *, importer: str | None = None, render_figures: bool = True
) -> Path:
    """Read a comparison and write its report to a new directory."""
    return write_report(load(input_path, importer), out, render_figures=render_figures)
