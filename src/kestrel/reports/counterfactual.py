"""Paired baseline-vs-perturbed evaluation report (``kestrel.counterfactual_report/v1``).

Compares unperturbed baseline outcomes and counterfactual perturbed outcomes side by side,
separating expected behavioral shifts from unintended invariance breaks and keeping perturbed
metrics strictly separate from baseline (real held-out) accuracy.
"""

from __future__ import annotations

import datetime as dt
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from kestrel.callables import load_python_callable
from kestrel.models import (
    AgentRunResult,
    EvalTask,
    EvaluationArtifact,
    GradeStatus,
    TaskResult,
)
from kestrel.models.common import StrictModel
from kestrel.recipes.counterfactual import CounterfactualManifest
from kestrel.recipes.models import ExpectedShift

COUNTERFACTUAL_REPORT_SCHEMA_VERSION = "kestrel.counterfactual_report/v1"

OutcomeClass = Literal[
    "incomplete_pair",
    "invariance_preserved",
    "invariance_break",
    "unexpected_flip_on_failed_baseline",
    "expected_shift_achieved",
    "expected_shift_missed",
    "shifted_from_failed_baseline",
    "both_failed",
]


class BaselineSummary(StrictModel):
    """Metrics computed exclusively on unperturbed baseline cases."""

    artifact_id: str
    case_id: str
    provenances: list[str] = Field(default_factory=list)
    splits: list[str] = Field(default_factory=list)
    n_tasks: int = 0
    n_graded: int = 0
    n_passed: int = 0
    n_failed: int = 0
    n_incomplete: int = 0
    pass_rate: float | None = None
    mean_score: float | None = None
    status_counts: dict[str, int] = Field(default_factory=dict)


class InvarianceBucketSummary(StrictModel):
    """Summary of invariance perturbations (where outputs should remain stable)."""

    n_pairs: int = 0
    n_complete: int = 0
    n_incomplete: int = 0
    invariance_preserved: int = 0
    invariance_breaks: int = 0
    unexpected_flip_on_failed_baseline: int = 0
    both_failed: int = 0
    retention_given_baseline_pass: float | None = None


class ShiftBucketSummary(StrictModel):
    """Summary of directional perturbations (abstain, flag_conflict, refuse, changed_target)."""

    n_pairs: int = 0
    n_complete: int = 0
    n_incomplete: int = 0
    expected_shift_achieved: int = 0
    expected_shift_missed: int = 0
    shifted_from_failed_baseline: int = 0
    both_failed: int = 0
    shift_rate_given_baseline_pass: float | None = None


class InvarianceSection(StrictModel):
    overall: InvarianceBucketSummary
    by_perturbation: dict[str, InvarianceBucketSummary] = Field(default_factory=dict)


class ExpectedShiftSection(StrictModel):
    overall: ShiftBucketSummary
    by_shift: dict[str, ShiftBucketSummary] = Field(default_factory=dict)
    by_perturbation: dict[str, ShiftBucketSummary] = Field(default_factory=dict)


class CounterfactualPairOutcome(StrictModel):
    parent_case_id: str
    variant_item_id: str
    perturbation_id: str
    expected_shift: ExpectedShift
    baseline_task_id: str | None = None
    perturbed_task_id: str
    baseline_status: str
    baseline_score: float | None = None
    baseline_passed: bool | None = None
    perturbed_status: str
    perturbed_score: float | None = None
    perturbed_passed: bool | None = None
    delta_score: float | None = None
    outcome_class: OutcomeClass
    rationale: str = ""
    detail: str = ""


class CounterfactualReport(StrictModel):
    schema_version: str = COUNTERFACTUAL_REPORT_SCHEMA_VERSION
    generated_at: str = Field(default_factory=lambda: dt.datetime.now(dt.UTC).isoformat())
    agent_name: str
    agent_version: str
    baseline_artifact_id: str
    perturbed_artifact_id: str
    comparator: str | None = None
    baseline_summary: BaselineSummary
    invariance_summary: InvarianceSection
    expected_shift_summary: ExpectedShiftSection
    pairs: list[CounterfactualPairOutcome] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


def _baseline_item_key(task: EvalTask) -> str:
    return task.source.original_item_id if task.source else task.task_id


def _is_perturbed_task(task: EvalTask) -> bool:
    return task.source is not None and task.source.parent_item_id is not None


def _summarize_baseline(
    artifact: EvaluationArtifact,
    baseline_tasks: list[EvalTask],
    results_by_task: dict[str, TaskResult],
) -> BaselineSummary:
    provenances = sorted(
        {str(s.provenance.value) for s in artifact.sources if s.provenance is not None}
    )
    splits = sorted(
        {
            *(str(s.split) for s in artifact.sources if s.split),
            *(str(t.split.value) for t in baseline_tasks if t.split is not None),
        }
    )
    statuses: Counter[str] = Counter()
    graded_scores: list[float] = []
    n_passed = 0
    n_failed = 0
    for task in baseline_tasks:
        res = results_by_task.get(task.task_id)
        if res is None:
            statuses["missing"] += 1
            continue
        statuses[res.status.value] += 1
        if res.status == GradeStatus.GRADED:
            if res.score is not None:
                graded_scores.append(float(res.score))
            if res.passed is True:
                n_passed += 1
            elif res.passed is False:
                n_failed += 1
    n_graded = statuses[GradeStatus.GRADED.value]
    n_incomplete = len(baseline_tasks) - n_graded
    pass_rate = (n_passed / n_graded) if n_graded else None
    mean_score = (sum(graded_scores) / len(graded_scores)) if graded_scores else None
    return BaselineSummary(
        artifact_id=artifact.artifact_id,
        case_id=artifact.case_id,
        provenances=provenances,
        splits=splits,
        n_tasks=len(baseline_tasks),
        n_graded=n_graded,
        n_passed=n_passed,
        n_failed=n_failed,
        n_incomplete=n_incomplete,
        pass_rate=round(pass_rate, 6) if pass_rate is not None else None,
        mean_score=round(mean_score, 6) if mean_score is not None else None,
        status_counts=dict(sorted(statuses.items())),
    )


def _classify_pair(
    *,
    expected_shift: ExpectedShift,
    b_res: TaskResult | None,
    p_res: TaskResult | None,
    override: dict[str, Any] | None = None,
) -> tuple[OutcomeClass, bool | None, bool | None, str]:
    override = override or {}
    if b_res is None or p_res is None:
        return "incomplete_pair", None, None, "missing baseline or perturbed task result"
    if (b_res.status != GradeStatus.GRADED or p_res.status != GradeStatus.GRADED) and (
        "baseline_passed" not in override or "perturbed_passed" not in override
    ):
            return (
                "incomplete_pair",
                b_res.passed,
                p_res.passed,
                f"ungraded status (baseline={b_res.status.value}, perturbed={p_res.status.value})",
            )

    b_pass = override.get("baseline_passed", b_res.passed)
    p_pass = override.get("perturbed_passed", p_res.passed)
    detail = str(override.get("detail") or "")
    if b_pass is None or p_pass is None:
        return "incomplete_pair", b_pass, p_pass, detail or "pass/fail unavailable"

    if expected_shift == ExpectedShift.INVARIANCE:
        inv_ok = override.get("invariance_preserved")
        if b_pass and p_pass:
            if inv_ok is False:
                return "invariance_break", b_pass, p_pass, detail or "comparator flagged divergence"
            return "invariance_preserved", b_pass, p_pass, detail
        if b_pass and not p_pass:
            return "invariance_break", b_pass, p_pass, detail or "baseline passed, perturbed failed"
        if not b_pass and p_pass:
            return (
                "unexpected_flip_on_failed_baseline",
                b_pass,
                p_pass,
                detail or "baseline failed, perturbed passed",
            )
        return "both_failed", b_pass, p_pass, detail

    # Directional shift: abstain, flag_conflict, refuse, changed_target
    shift_ok = override.get("shift_achieved", p_pass)
    if shift_ok is None:
        return "incomplete_pair", b_pass, p_pass, detail or "shift outcome unavailable"
    if b_pass and shift_ok:
        return "expected_shift_achieved", b_pass, bool(shift_ok), detail
    if b_pass and not shift_ok:
        return (
            "expected_shift_missed",
            b_pass,
            bool(shift_ok),
            detail or f"expected {expected_shift.value} shift was not observed",
        )
    if not b_pass and shift_ok:
        return (
            "shifted_from_failed_baseline",
            b_pass,
            bool(shift_ok),
            detail or "perturbed shift observed, but baseline failed",
        )
    return "both_failed", b_pass, bool(shift_ok), detail


def _summarize_invariance(pairs: list[CounterfactualPairOutcome]) -> InvarianceBucketSummary:
    counts = Counter(p.outcome_class for p in pairs)
    n_incomplete = counts["incomplete_pair"]
    n_complete = len(pairs) - n_incomplete
    preserved = counts["invariance_preserved"]
    breaks = counts["invariance_break"]
    denom = preserved + breaks
    return InvarianceBucketSummary(
        n_pairs=len(pairs),
        n_complete=n_complete,
        n_incomplete=n_incomplete,
        invariance_preserved=preserved,
        invariance_breaks=breaks,
        unexpected_flip_on_failed_baseline=counts["unexpected_flip_on_failed_baseline"],
        both_failed=counts["both_failed"],
        retention_given_baseline_pass=round(preserved / denom, 6) if denom else None,
    )


def _summarize_shifts(pairs: list[CounterfactualPairOutcome]) -> ShiftBucketSummary:
    counts = Counter(p.outcome_class for p in pairs)
    n_incomplete = counts["incomplete_pair"]
    n_complete = len(pairs) - n_incomplete
    achieved = counts["expected_shift_achieved"]
    missed = counts["expected_shift_missed"]
    denom = achieved + missed
    return ShiftBucketSummary(
        n_pairs=len(pairs),
        n_complete=n_complete,
        n_incomplete=n_incomplete,
        expected_shift_achieved=achieved,
        expected_shift_missed=missed,
        shifted_from_failed_baseline=counts["shifted_from_failed_baseline"],
        both_failed=counts["both_failed"],
        shift_rate_given_baseline_pass=round(achieved / denom, 6) if denom else None,
    )


def build_counterfactual_report(
    *,
    baseline_artifact: EvaluationArtifact,
    baseline_run: AgentRunResult,
    perturbed_artifact: EvaluationArtifact | None = None,
    perturbed_run: AgentRunResult | None = None,
    comparator: str | None = None,
) -> CounterfactualReport:
    """Compare baseline and counterfactual perturbed outcomes side by side.

    Pass ``perturbed_artifact=None`` and ``perturbed_run=None`` when a single paired artifact and
    run contain both baseline and perturbed tasks.
    """
    p_artifact = perturbed_artifact or baseline_artifact
    p_run = perturbed_run or baseline_run

    if baseline_run.artifact_id != baseline_artifact.artifact_id:
        raise ValueError(
            f"baseline run artifact_id {baseline_run.artifact_id!r} != "
            f"baseline artifact {baseline_artifact.artifact_id!r}"
        )
    if p_run.artifact_id != p_artifact.artifact_id:
        raise ValueError(
            f"perturbed run artifact_id {p_run.artifact_id!r} != "
            f"perturbed artifact {p_artifact.artifact_id!r}"
        )

    comp_fn = load_python_callable(comparator, label="comparator") if comparator else None

    baseline_tasks = [t for t in baseline_artifact.tasks if not _is_perturbed_task(t)]
    perturbed_tasks = [t for t in p_artifact.tasks if _is_perturbed_task(t)]
    if not perturbed_tasks:
        raise ValueError("perturbed artifact contains no counterfactual tasks with parent lineage")

    b_results = {r.task_id: r for r in baseline_run.results}
    p_results = {r.task_id: r for r in p_run.results}
    b_tasks_by_item = {_baseline_item_key(t): t for t in baseline_tasks}

    manifest_pairs: dict[str, dict[str, Any]] = {}
    raw_cf = p_artifact.extra.get("counterfactual")
    if isinstance(raw_cf, dict):
        try:
            manifest = CounterfactualManifest.model_validate(raw_cf)
            manifest_pairs = {p.variant_task_id: p.model_dump(mode="json") for p in manifest.pairs}
        except ValueError:
            manifest_pairs = {}

    baseline_summary = _summarize_baseline(baseline_artifact, baseline_tasks, b_results)

    pair_outcomes: list[CounterfactualPairOutcome] = []
    for p_task in perturbed_tasks:
        assert p_task.source is not None and p_task.source.parent_item_id is not None
        parent_id = p_task.source.parent_item_id
        pert_id = p_task.source.perturbation_id or "unknown"
        raw_shift = p_task.source.expected_shift
        if raw_shift is None:
            raise ValueError(f"perturbed task {p_task.task_id} missing expected_shift")
        shift = ExpectedShift(raw_shift)

        b_task = b_tasks_by_item.get(parent_id)
        b_res = b_results.get(b_task.task_id) if b_task is not None else None
        p_res = p_results.get(p_task.task_id)
        pair_meta = manifest_pairs.get(p_task.task_id, {})

        override: dict[str, Any] | None = None
        if comp_fn is not None and b_task is not None and b_res is not None and p_res is not None:
            raw_out = comp_fn(b_task, b_res, p_task, p_res, pair_meta)
            if not isinstance(raw_out, dict):
                raise TypeError(
                    f"comparator {comparator!r} must return a dict, got {type(raw_out).__name__}"
                )
            override = raw_out

        outcome_cls, b_pass, p_pass, detail = _classify_pair(
            expected_shift=shift, b_res=b_res, p_res=p_res, override=override
        )
        b_score = b_res.score if b_res is not None else None
        p_score = p_res.score if p_res is not None else None
        delta = (
            round(float(p_score) - float(b_score), 6)
            if b_score is not None and p_score is not None
            else None
        )
        pair_outcomes.append(
            CounterfactualPairOutcome(
                parent_case_id=parent_id,
                variant_item_id=p_task.source.original_item_id,
                perturbation_id=pert_id,
                expected_shift=shift,
                baseline_task_id=b_task.task_id if b_task else None,
                perturbed_task_id=p_task.task_id,
                baseline_status=b_res.status.value if b_res else "missing",
                baseline_score=b_score,
                baseline_passed=b_pass,
                perturbed_status=p_res.status.value if p_res else "missing",
                perturbed_score=p_score,
                perturbed_passed=p_pass,
                delta_score=delta,
                outcome_class=outcome_cls,
                rationale=str(pair_meta.get("rationale") or ""),
                detail=detail,
            )
        )

    pair_outcomes.sort(key=lambda x: (x.parent_case_id, x.perturbation_id, x.variant_item_id))

    inv_pairs = [p for p in pair_outcomes if p.expected_shift == ExpectedShift.INVARIANCE]
    shift_pairs = [p for p in pair_outcomes if p.expected_shift != ExpectedShift.INVARIANCE]

    inv_by_pert: dict[str, list[CounterfactualPairOutcome]] = defaultdict(list)
    for p in inv_pairs:
        inv_by_pert[p.perturbation_id].append(p)

    shift_by_kind: dict[str, list[CounterfactualPairOutcome]] = defaultdict(list)
    shift_by_pert: dict[str, list[CounterfactualPairOutcome]] = defaultdict(list)
    for p in shift_pairs:
        shift_by_kind[p.expected_shift.value].append(p)
        shift_by_pert[p.perturbation_id].append(p)

    limitations = [
        "Perturbed outcomes measure controlled invariance and directional sensitivity on derived "
        "variants and are reported separately from baseline real-case accuracy.",
        "Incomplete or ungraded pairs are counted explicitly and excluded from pass/shift rates.",
    ]
    if "generated" in baseline_summary.provenances:
        limitations.append(
            "Baseline artifact includes generated provenance; do not treat baseline_summary as "
            "real held-out accuracy."
        )

    return CounterfactualReport(
        agent_name=p_run.agent_name,
        agent_version=p_run.agent_version,
        baseline_artifact_id=baseline_artifact.artifact_id,
        perturbed_artifact_id=p_artifact.artifact_id,
        comparator=comparator,
        baseline_summary=baseline_summary,
        invariance_summary=InvarianceSection(
            overall=_summarize_invariance(inv_pairs),
            by_perturbation={
                k: _summarize_invariance(v) for k, v in sorted(inv_by_pert.items())
            },
        ),
        expected_shift_summary=ExpectedShiftSection(
            overall=_summarize_shifts(shift_pairs),
            by_shift={k: _summarize_shifts(v) for k, v in sorted(shift_by_kind.items())},
            by_perturbation={
                k: _summarize_shifts(v) for k, v in sorted(shift_by_pert.items())
            },
        ),
        pairs=pair_outcomes,
        limitations=limitations,
    )


def _fmt_rate(val: float | None) -> str:
    return f"{val:.1%}" if val is not None else "n/a"


def render_counterfactual_markdown(report: CounterfactualReport) -> str:
    """Render a concise Markdown summary separating baseline, invariance, and shift metrics."""
    b = report.baseline_summary
    inv = report.invariance_summary.overall
    sh = report.expected_shift_summary.overall
    lines = [
        f"# Counterfactual evaluation report ({report.agent_name} v{report.agent_version})",
        "",
        f"- Baseline artifact: `{report.baseline_artifact_id}` (case `{b.case_id}`, "
        f"provenance: {', '.join(b.provenances) or 'unknown'})",
        f"- Perturbed artifact: `{report.perturbed_artifact_id}`",
        "",
        "## Baseline summary (unperturbed cases only)",
        "",
        "| Tasks | Graded | Passed | Failed | Incomplete | Pass rate | Mean score |",
        "|---:|---:|---:|---:|---:|---:|---:|",
        f"| {b.n_tasks} | {b.n_graded} | {b.n_passed} | {b.n_failed} | {b.n_incomplete} | "
        f"{_fmt_rate(b.pass_rate)} | "
        f"{f'{b.mean_score:.3f}' if b.mean_score is not None else 'n/a'} |",
        "",
        "## Invariance perturbations (unintended regression checks)",
        "",
        "| Perturbation | Pairs | Complete | Preserved | Breaks | "
        "Flip (failed base) | Both failed | Incomplete | Retention (base pass) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        f"| **overall** | {inv.n_pairs} | {inv.n_complete} | {inv.invariance_preserved} | "
        f"{inv.invariance_breaks} | {inv.unexpected_flip_on_failed_baseline} | "
        f"{inv.both_failed} | {inv.n_incomplete} | "
        f"{_fmt_rate(inv.retention_given_baseline_pass)} |",
    ]
    for pert, bucket in report.invariance_summary.by_perturbation.items():
        lines.append(
            f"| `{pert}` | {bucket.n_pairs} | {bucket.n_complete} | "
            f"{bucket.invariance_preserved} | {bucket.invariance_breaks} | "
            f"{bucket.unexpected_flip_on_failed_baseline} | {bucket.both_failed} | "
            f"{bucket.n_incomplete} | {_fmt_rate(bucket.retention_given_baseline_pass)} |"
        )
    lines.extend(
        [
            "",
            "## Expected behavioral shifts (abstain / flag_conflict / refuse / changed_target)",
            "",
            "| Group | Pairs | Complete | Achieved | Missed | "
            "Shifted (failed base) | Both failed | Incomplete | Shift rate (base pass) |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
            f"| **overall** | {sh.n_pairs} | {sh.n_complete} | {sh.expected_shift_achieved} | "
            f"{sh.expected_shift_missed} | {sh.shifted_from_failed_baseline} | "
            f"{sh.both_failed} | {sh.n_incomplete} | "
            f"{_fmt_rate(sh.shift_rate_given_baseline_pass)} |",
        ]
    )
    for shift_name, bucket in report.expected_shift_summary.by_shift.items():
        lines.append(
            f"| shift:`{shift_name}` | {bucket.n_pairs} | {bucket.n_complete} | "
            f"{bucket.expected_shift_achieved} | {bucket.expected_shift_missed} | "
            f"{bucket.shifted_from_failed_baseline} | {bucket.both_failed} | "
            f"{bucket.n_incomplete} | {_fmt_rate(bucket.shift_rate_given_baseline_pass)} |"
        )
    for pert, bucket in report.expected_shift_summary.by_perturbation.items():
        lines.append(
            f"| pert:`{pert}` | {bucket.n_pairs} | {bucket.n_complete} | "
            f"{bucket.expected_shift_achieved} | {bucket.expected_shift_missed} | "
            f"{bucket.shifted_from_failed_baseline} | {bucket.both_failed} | "
            f"{bucket.n_incomplete} | {_fmt_rate(bucket.shift_rate_given_baseline_pass)} |"
        )
    lines.extend(
        [
            "",
            "## Paired case outcomes",
            "",
            "| Base case | Perturbation | Expected shift | Base pass | "
            "Pert pass | Delta | Outcome | Detail |",
            "|---|---|---|---:|---:|---:|---|---|",
        ]
    )
    for p in report.pairs:
        delta = f"{p.delta_score:+.3f}" if p.delta_score is not None else "n/a"
        lines.append(
            f"| `{p.parent_case_id}` | `{p.perturbation_id}` | `{p.expected_shift.value}` | "
            f"{p.baseline_passed} | {p.perturbed_passed} | {delta} | "
            f"`{p.outcome_class}` | {p.detail} |"
        )
    lines.extend(["", "## Limitations", ""])
    for lim in report.limitations:
        lines.append(f"- {lim}")
    return "\n".join(lines) + "\n"


def write_counterfactual_report(
    report: CounterfactualReport, out_dir: str | Path
) -> tuple[Path, Path]:
    """Write ``counterfactual_report.json`` and ``counterfactual_report.md``."""
    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)
    json_path = dest / "counterfactual_report.json"
    md_path = dest / "counterfactual_report.md"
    json_path.write_text(
        json.dumps(report.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    md_path.write_text(render_counterfactual_markdown(report), encoding="utf-8")
    return json_path, md_path
