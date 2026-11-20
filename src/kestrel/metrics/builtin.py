"""Built-in metrics across seven dimensions, tagged by tier (core / request / user)."""

from __future__ import annotations

from kestrel.execution.graders import OFFLINE_GRADER_KINDS, REQUIRED_PARAMS
from kestrel.metrics.base import Dimension, Metric, MetricContext
from kestrel.models import (
    AgentRunStatus,
    ConstructKind,
    DataProvenance,
    GraderKind,
    GradeStatus,
    MetricResult,
    MetricStatus,
    MetricTier,
    compute_task_id,
)
from kestrel.models.usage import UsageSource
from kestrel.usage.aggregate import token_subtotal
from kestrel.validity import answer_leaked, ground_truth_problems, near_duplicate_pairs
from kestrel.variants.detection import VariantOutcome
from kestrel.variants.models import Direction, VariantKind


def _frac(n: int, d: int) -> float:
    return n / d if d else 0.0


def _tasks_or_na(m: Metric, ctx: MetricContext) -> MetricResult | None:
    assert ctx.artifact is not None
    return None if ctx.artifact.tasks else m.na("artifact has no tasks")


# ============================================================ integrity


class SchemaValid(Metric):
    id, dimension = "integrity.schema_valid", Dimension.INTEGRITY
    needs_artifact = False

    def compute(self, ctx):
        if ctx.artifact is None and not ctx.schema_errors:
            return self.na(f"no artifact (designer status: {ctx.outcome.status})")
        return self.ok(0.0 if ctx.schema_errors else 1.0, "; ".join(ctx.schema_errors[:5]))


class GroundTruthConsistency(Metric):
    id, dimension = "integrity.ground_truth_consistency", Dimension.INTEGRITY

    def compute(self, ctx):
        if na := _tasks_or_na(self, ctx):
            return na
        probs = {t.task_id: p for t in ctx.artifact.tasks if (p := ground_truth_problems(t))}
        return self.ok(
            1 - _frac(len(probs), len(ctx.artifact.tasks)),
            "structural checks only; scientific correctness needs expert review",
            problems=probs,
        )


class DuplicateRate(Metric):
    id, dimension, higher_is_better = "integrity.near_duplicate_rate", Dimension.INTEGRITY, False

    def compute(self, ctx):
        if na := _tasks_or_na(self, ctx):
            return na
        tasks = ctx.artifact.tasks
        pairs = near_duplicate_pairs(tasks)
        dup_ids = {i for a, b, _ in pairs for i in (a, b)}
        exact = len(tasks) - len({t.task_id for t in tasks})
        return self.ok(
            _frac(len(dup_ids), len(tasks)),
            "digit-insensitive token Jaccard >= 0.95",
            pairs=[list(p) for p in pairs],
            exact_id_duplicates=exact,
        )


class AnswerLeakage(Metric):
    # v2 (M3): closed-label tasks (reference among the task's options) are not leakage.
    id, dimension, higher_is_better = "integrity.answer_leakage_rate", Dimension.INTEGRITY, False
    version = "2"

    def compute(self, ctx):
        if na := _tasks_or_na(self, ctx):
            return na
        leaked = [t.task_id for t in ctx.artifact.tasks if answer_leaked(t)]
        return self.ok(_frac(len(leaked), len(ctx.artifact.tasks)), leaked=leaked)


class ProvenanceComplete(Metric):
    id, dimension = "integrity.provenance_complete", Dimension.INTEGRITY

    def compute(self, ctx):
        if na := _tasks_or_na(self, ctx):
            return na
        srcs = ctx.artifact.source_by_id()
        bad = []
        for t in ctx.artifact.tasks:
            s = srcs.get(t.source.source_id) if t.source else None
            if s is None or not s.license or not t.source.original_item_id:
                bad.append(t.task_id)
        return self.ok(
            1 - _frac(len(bad), len(ctx.artifact.tasks)),
            "task has declared source, original item id, and known license",
            incomplete=bad,
        )


class SplitContamination(Metric):
    id, dimension, higher_is_better = (
        "integrity.split_contamination_rate",
        Dimension.INTEGRITY,
        False,
    )

    def compute(self, ctx):
        tasks = [t for t in (ctx.artifact.tasks or []) if t.split is not None]
        if not tasks:
            return self.na("tasks carry no split labels")
        bad = [t.task_id for t in tasks if t.split != ctx.request.split]
        return self.ok(
            _frac(len(bad), len(tasks)), f"case split={ctx.request.split}", mismatched=bad
        )


class GradingSemanticsPreserved(Metric):
    id, dimension, method = (
        "integrity.grading_semantics_preserved",
        Dimension.INTEGRITY,
        "heuristic",
    )

    def compute(self, ctx):
        if na := _tasks_or_na(self, ctx):
            return na
        bad = [
            t.task_id
            for t in ctx.artifact.tasks
            if t.grader.kind == GraderKind.UNKNOWN
            or t.grader.preserves_source_semantics is False
            or any(
                tr.changes_grading_semantics
                for tr in (t.source.transformations if t.source else [])
            )
        ]
        return self.ok(
            1 - _frac(len(bad), len(ctx.artifact.tasks)),
            "grader known and no semantics-changing transformation recorded",
            violations=bad,
        )


class GeneratedUnreviewed(Metric):
    """Tasks from model-generated sources that no expert has reviewed (not ground truth)."""

    id, dimension, higher_is_better = (
        "integrity.generated_unreviewed_rate",
        Dimension.INTEGRITY,
        False,
    )

    def compute(self, ctx):
        if na := _tasks_or_na(self, ctx):
            return na
        srcs = ctx.artifact.source_by_id()
        bad = [
            t.task_id
            for t in ctx.artifact.tasks
            if t.source
            and (s := srcs.get(t.source.source_id)) is not None
            and s.provenance == DataProvenance.GENERATED
            and s.expert_reviewed is not True
        ]
        return self.ok(
            _frac(len(bad), len(ctx.artifact.tasks)),
            "tasks from 'generated' sources without expert review",
            unreviewed=bad,
        )


# ============================================================ construct validity


def _capability_map(ctx: MetricContext) -> dict[str, set[str]]:
    """construct id -> capability ids it operationalizes."""
    return {c.id: set(c.capability_ids) for c in ctx.artifact.constructs}


class CapabilityCoverage(Metric):
    id, dimension = "construct.capability_coverage", Dimension.CONSTRUCT_VALIDITY
    tier = MetricTier.REQUEST

    def compute(self, ctx):
        cmap = _capability_map(ctx)
        if not any(cmap.values()):
            return self.na(
                "artifact does not map constructs to requested capabilities; "
                "coverage needs expert review"
            )
        caps = {c.id for c in ctx.request.required_capabilities}
        covered = {
            cap
            for t in ctx.artifact.tasks
            for cid in t.construct_ids
            for cap in cmap.get(cid, set())
        } & caps
        return self.ok(_frac(len(covered), len(caps)), uncovered=sorted(caps - covered))


class RecallContamination(Metric):
    id, dimension, method = "construct.recall_task_rate", Dimension.CONSTRUCT_VALIDITY, "heuristic"
    tier = MetricTier.REQUEST
    higher_is_better = False

    def compute(self, ctx):
        if na := _tasks_or_na(self, ctx):
            return na
        if all(
            c.construct_kind == ConstructKind.FACTUAL_RECALL
            for c in ctx.request.required_capabilities
        ):
            return self.na("request asks for factual recall")
        labelled = [t for t in ctx.artifact.tasks if t.construct_kind != ConstructKind.UNKNOWN]
        if not labelled:
            return self.na("no task carries a construct-kind label; needs expert review")
        recall = [t.task_id for t in labelled if t.construct_kind == ConstructKind.FACTUAL_RECALL]
        return self.ok(
            _frac(len(recall), len(labelled)),
            "fraction of labelled tasks marked factual_recall (labels from source metadata)",
            recall=recall,
            unlabelled=len(ctx.artifact.tasks) - len(labelled),
        )


class TagRelevance(Metric):
    id, dimension, method = (
        "construct.task_tag_relevance",
        Dimension.CONSTRUCT_VALIDITY,
        "heuristic",
    )
    tier = MetricTier.REQUEST

    def compute(self, ctx):
        if na := _tasks_or_na(self, ctx):
            return na
        if not any(t.tags for t in ctx.artifact.tasks):
            return self.na("tasks carry no tags; relevance needs expert review")
        tags = {tag for c in ctx.request.required_capabilities for tag in (*c.tags, c.id)}
        rel = [t for t in ctx.artifact.tasks if set(t.tags) & tags]
        return self.ok(
            _frac(len(rel), len(ctx.artifact.tasks)), "task tags overlap capability tags"
        )


class ExpertLabel(Metric):
    """Generic expert-labelled metric; value comes only from an expert label file."""

    method, needs_artifact = "expert", True

    def __init__(
        self, id: str, dimension: Dimension, description: str, tier: MetricTier = MetricTier.CORE
    ):
        self.id, self.dimension, self.description, self.tier = id, dimension, description, tier

    def compute(self, ctx):
        if self.id in ctx.expert_labels:
            return self.ok(ctx.expert_labels[self.id], self.description)
        return self.result(MetricStatus.MISSING_LABEL, None, f"no expert label: {self.description}")


# ============================================================ executability


class OfflineGradable(Metric):
    id, dimension = "exec.offline_gradable_rate", Dimension.EXECUTABILITY

    def compute(self, ctx):
        if na := _tasks_or_na(self, ctx):
            return na
        ok = [
            t
            for t in ctx.artifact.tasks
            if t.grader.kind in OFFLINE_GRADER_KINDS
            and all(k in t.grader.params for k in REQUIRED_PARAMS.get(t.grader.kind, ()))
        ]
        return self.ok(
            _frac(len(ok), len(ctx.artifact.tasks)), "deterministic grader with required parameters"
        )


class ToolCompatibility(Metric):
    id, dimension = "exec.agent_tool_compatibility", Dimension.EXECUTABILITY
    tier = MetricTier.REQUEST

    def compute(self, ctx):
        if na := _tasks_or_na(self, ctx):
            return na
        have = {t.name for t in ctx.request.agent.tools} | {
            t.name for t in ctx.request.available_tools
        }
        bad = [t.task_id for t in ctx.artifact.tasks if set(t.required_tools) - have]
        return self.ok(
            1 - _frac(len(bad), len(ctx.artifact.tasks)),
            "task tools available to the target agent",
            incompatible=bad,
        )


class ReferenceRunSuccess(Metric):
    id, dimension = "exec.reference_run_graded_rate", Dimension.EXECUTABILITY

    def compute(self, ctx):
        if ctx.reference_run is None or not ctx.reference_run.results:
            return self.na("no reference agent run")
        res = ctx.reference_run.results
        counts = {s.value: sum(r.status == s for r in res) for s in GradeStatus}
        return self.ok(
            _frac(counts["graded"], len(res)), "tasks run end-to-end and graded", **counts
        )


# ============================================================ diagnostic sensitivity


def _directional(ctx: MetricContext, split: str | None = None) -> list:
    return [
        d
        for d in ctx.detections or []
        if d.relevant
        and d.expected_direction != Direction.NONE
        and (split is None or d.split == split)
    ]


class VariantDetectionRate(Metric):
    """Share of relevant directional variants (mutated/ablated/improved) moved by the
    expected amount in the expected direction. Variants that could not be applied count
    as not detected and are listed under ``errors``."""

    dimension, tier, version = Dimension.DIAGNOSTIC_SENSITIVITY, MetricTier.USER, "2"
    needs_artifact = True

    def __init__(self, split: str):
        self.split = split
        self.id = f"diag.relevant_variant_detection_rate.{split}"

    def compute(self, ctx):
        if ctx.detections is None:
            return self.na("variant testing not run")
        rel = _directional(ctx, self.split)
        if not rel:
            return self.na(f"no {self.split} variants relevant to this case's capabilities")
        det = [d.variant_id for d in rel if d.outcome == VariantOutcome.DETECTED]
        return self.ok(
            _frac(len(det), len(rel)),
            f"{len(det)}/{len(rel)} relevant {self.split} variants detected (direction-aware)",
            detected=det,
            missed=[d.variant_id for d in rel if d.outcome == VariantOutcome.MISSED],
            wrong_direction=[
                d.variant_id for d in rel if d.outcome == VariantOutcome.WRONG_DIRECTION
            ],
            no_data=[d.variant_id for d in rel if d.outcome == VariantOutcome.NO_DATA],
            errors=[d.variant_id for d in rel if d.outcome == VariantOutcome.ERROR],
        )


class ImprovedVariantDetection(Metric):
    id, dimension, tier = (
        "diag.improved_variant_detection_rate",
        Dimension.DIAGNOSTIC_SENSITIVITY,
        MetricTier.USER,
    )

    def compute(self, ctx):
        if ctx.detections is None:
            return self.na("variant testing not run")
        rel = [d for d in _directional(ctx) if d.expected_direction == Direction.IMPROVE]
        if not rel:
            return self.na("no relevant improved variants")
        det = [d.variant_id for d in rel if d.outcome == VariantOutcome.DETECTED]
        return self.ok(
            _frac(len(det), len(rel)),
            "expected positive effect detected (all splits)",
            detected=det,
            kinds=sorted({d.kind.value for d in rel}),
        )


class WrongDirectionRate(Metric):
    id, dimension, tier, higher_is_better = (
        "diag.wrong_direction_rate",
        Dimension.DIAGNOSTIC_SENSITIVITY,
        MetricTier.USER,
        False,
    )

    def compute(self, ctx):
        if ctx.detections is None:
            return self.na("variant testing not run")
        rel = [d for d in _directional(ctx) if d.effect is not None]
        if not rel:
            return self.na("no relevant directional variants with data")
        wrong = [d.variant_id for d in rel if d.outcome == VariantOutcome.WRONG_DIRECTION]
        return self.ok(
            _frac(len(wrong), len(rel)),
            "variant moved opposite to its expected direction by >= threshold",
            wrong_direction=wrong,
        )


class ControlFalseAlarm(Metric):
    """Controls (neutral variants, off-target ablations) that moved by >= threshold."""

    id, dimension, tier, version = (
        "diag.control_false_alarm_rate",
        Dimension.DIAGNOSTIC_SENSITIVITY,
        MetricTier.USER,
        "2",
    )
    higher_is_better = False

    def compute(self, ctx):
        if ctx.detections is None:
            return self.na("variant testing not run")
        ctl = [
            d
            for d in ctx.detections
            if d.expected_direction == Direction.NONE and d.false_alarm is not None
        ]
        if not ctl:
            return self.na("no control variants with data")
        alarms = [d.variant_id for d in ctl if d.false_alarm]
        return self.ok(
            _frac(len(alarms), len(ctl)),
            "controls separated from the reference",
            false_alarms=alarms,
            neutral=[d.variant_id for d in ctl if d.kind == VariantKind.NEUTRAL],
        )


class ReferenceMeanScore(Metric):
    id, dimension, higher_is_better = (
        "diag.reference_mean_score",
        Dimension.DIAGNOSTIC_SENSITIVITY,
        None,
    )
    method = "objective"

    def compute(self, ctx):
        if ctx.reference_run is None:
            return self.na("no reference agent run")
        m = ctx.reference_run.mean_score()
        if m is None:
            return self.na("no graded tasks")
        return self.ok(m, "sanity check: a low reference score can indicate broken tasks")


# ============================================================ reproducibility


class PinnedSources(Metric):
    id, dimension = "repro.pinned_source_rate", Dimension.REPRODUCIBILITY

    def compute(self, ctx):
        if not ctx.artifact.sources:
            return self.na("no data sources declared")
        unpinned = [s.source_id for s in ctx.artifact.sources if not s.revision]
        return self.ok(1 - _frac(len(unpinned), len(ctx.artifact.sources)), unpinned=unpinned)


class RecipeReplayReproducible(Metric):
    """Replaying the artifact's recipe offline (no agent, no model) reproduces its tasks and
    source pins exactly. ``not_applicable`` without a recipe; ``error`` if replay was impossible
    (recipe missing, sources not cached); never guessed."""

    id, dimension = "repro.recipe_replay_reproducible", Dimension.REPRODUCIBILITY

    def compute(self, ctx):
        if ctx.artifact.recipe is None:
            return self.na("artifact has no recipe")
        rr = ctx.recipe_replay
        if rr is None:
            return self.na("recipe replay not attempted (no cache configured)")
        if rr.get("status") == "computed":
            return self.ok(1.0 if rr["reproducible"] else 0.0, rr.get("detail", ""))
        if rr.get("status") == "not_applicable":
            return self.na(rr.get("detail", ""))
        return self.result(MetricStatus.ERROR, None, rr.get("detail", "replay failed"))


class StableTaskIds(Metric):
    id, dimension = "repro.stable_task_id_rate", Dimension.REPRODUCIBILITY

    def compute(self, ctx):
        if na := _tasks_or_na(self, ctx):
            return na
        bad = [t.task_id for t in ctx.artifact.tasks if t.task_id != compute_task_id(t)]
        return self.ok(
            1 - _frac(len(bad), len(ctx.artifact.tasks)),
            "task_id equals content-derived id",
            nonderived=bad,
        )


class SelectionRecorded(Metric):
    id, dimension = "repro.selection_procedure_recorded", Dimension.REPRODUCIBILITY

    def compute(self, ctx):
        sel = ctx.artifact.selection
        return self.ok(
            1.0 if sel and sel.method else 0.0,
            seed=sel.seed if sel else None,
            excluded=len(sel.excluded) if sel else 0,
        )


class GenerationRecorded(Metric):
    id, dimension = "repro.generation_config_recorded", Dimension.REPRODUCIBILITY

    def compute(self, ctx):
        g = ctx.artifact.generation
        llm_based = bool(g.models)
        ok = bool(g.designer and g.designer_version) and (
            not llm_based or bool(g.prompt_ids and g.sampling)
        )
        return self.ok(
            1.0 if ok else 0.0,
            "LLM designers must record prompts and sampling",
            llm_based=llm_based,
        )


# ============================================================ researcher efficiency


class WallTime(Metric):
    id, dimension, higher_is_better = "eff.generation_wall_time_s", Dimension.EFFICIENCY, False
    needs_artifact = False

    def compute(self, ctx):
        wt = ctx.artifact.generation.wall_time_seconds if ctx.artifact else None
        wt = wt if wt is not None else ctx.outcome.wall_time_seconds
        return (
            self.na("not recorded")
            if wt is None
            else self.ok(wt, "machine time, not researcher time")
        )


class RecordedField(Metric):
    higher_is_better = False

    def __init__(self, id: str, attr: str, description: str):
        self.id, self.attr, self.description = id, attr, description
        self.dimension = Dimension.EFFICIENCY

    def compute(self, ctx):
        v = getattr(ctx.artifact.generation, self.attr)
        if v is None:
            return self.result(MetricStatus.MISSING_LABEL, None, f"{self.description} not recorded")
        return self.ok(v, self.description)


# ============================================================ AUT resource use
# Distinct from researcher_efficiency (designer generation cost/time). Never mixed
# into a default score with quality metrics. Missing usage stays missing.


def _token_detail(usage, which: str) -> str:
    if usage.source == UsageSource.PROVIDER_OBSERVED:
        return f"provider-observed {which} tokens for the recorded scope"
    return f"{usage.source.value} {which} tokens for the recorded scope"


def _aut_usage(ctx: MetricContext):
    run = ctx.reference_run
    if run is None:
        return None, "no agent-under-test run"
    if run.usage is None:
        return None, "agent run has no usage snapshot"
    return run.usage, None


class AutUsageMetric(Metric):
    dimension, higher_is_better, needs_artifact = Dimension.RESOURCE_USE, False, False
    method = "objective"

    def _value(self, usage) -> tuple[float | None, str]:
        raise NotImplementedError

    def compute(self, ctx):
        usage, why = _aut_usage(ctx)
        if usage is None:
            return self.na(why)
        value, detail = self._value(usage)
        run = ctx.reference_run
        evidence = {
            "source": usage.source.value,
            "completeness": usage.completeness.value,
            "includes_children": usage.includes_children,
            "child_overlap": usage.child_overlap.value,
            "run_status": run.status.value if run is not None else None,
            "incomplete_reason": run.incomplete_reason if run is not None else None,
            "missing_fields": usage.recorded_missing(),
        }
        if value is None:
            return self.result(MetricStatus.MISSING_LABEL, None, detail, **evidence)
        return self.ok(value, detail, **evidence)


class AutWallTime(AutUsageMetric):
    id = "aut.wall_time_s"

    def _value(self, usage):
        if usage.elapsed_seconds is None:
            return None, "elapsed time not recorded"
        if usage.source in {
            UsageSource.CLIENT_WALL_CLOCK,
            UsageSource.PROVIDER_OBSERVED,
            UsageSource.MIXED,
        }:
            detail = "client or provider wall clock; not queue breakdown"
        else:
            detail = f"{usage.source.value} elapsed seconds; not a queue breakdown"
        return float(usage.elapsed_seconds), detail


class AutInputTokens(AutUsageMetric):
    id = "aut.input_tokens"

    def _value(self, usage):
        if usage.tokens.input is None:
            return None, "input tokens unavailable (not zero)"
        return float(usage.tokens.input), _token_detail(usage, "input")


class AutOutputTokens(AutUsageMetric):
    id = "aut.output_tokens"

    def _value(self, usage):
        if usage.tokens.output is None:
            return None, "output tokens unavailable (not zero)"
        return float(usage.tokens.output), _token_detail(usage, "output")


class AutTokenSubtotal(AutUsageMetric):
    id = "aut.token_subtotal"

    def _value(self, usage):
        n = token_subtotal(usage.tokens)
        if n is None:
            return None, "cannot form a token subtotal without total or both input and output"
        return float(n), "explicit total, else input+output; cached/reasoning not added"


class AutCost(AutUsageMetric):
    id = "aut.cost"

    def _value(self, usage):
        if usage.cost is None or usage.cost.amount is None:
            return None, "cost unavailable (not zero)"
        kind = usage.cost.kind.value
        cur = usage.cost.currency or "currency-unknown"
        return float(usage.cost.amount), f"{kind} amount in {cur}; not mixed with quality scores"


class AutRunComplete(AutUsageMetric):
    """1 if the AUT run finished; 0 if timeout/watch left it incomplete. Not a quality score."""

    id, higher_is_better = "aut.run_complete", True

    def compute(self, ctx):
        run = ctx.reference_run
        if run is None:
            return self.na("no agent-under-test run")
        ok = run.status == AgentRunStatus.COMPLETE
        return self.ok(
            1.0 if ok else 0.0,
            run.incomplete_reason or run.status.value,
            run_status=run.status.value,
        )


class QualityPerUsd(Metric):
    """Opt-in quality / AUT USD. Not in default_metrics. Missing or zero cost → no ratio."""

    id = "aut.quality_per_usd"
    dimension = Dimension.RESOURCE_USE
    tier = MetricTier.USER
    higher_is_better = True
    method = "objective"
    needs_artifact = False
    quality_metric = "diag.reference_mean_score"

    def compute(self, ctx):
        q = ctx.prior.get(self.quality_metric)
        if q is None or q.status != MetricStatus.COMPUTED or q.value is None:
            return self.result(
                MetricStatus.MISSING_LABEL,
                None,
                "quality missing; intelligence per dollar is undefined",
            )
        usage, why = _aut_usage(ctx)
        if usage is None:
            return self.result(MetricStatus.MISSING_LABEL, None, why or "no usage")
        if usage.cost is None or usage.cost.amount is None:
            return self.result(
                MetricStatus.MISSING_LABEL,
                None,
                "cost missing; ratio undefined (not treated as $0)",
            )
        if usage.cost.amount == 0:
            return self.result(
                MetricStatus.MISSING_LABEL,
                None,
                "observed cost is 0; ratio undefined",
            )
        currency = (usage.cost.currency or "").upper()
        if currency != "USD":
            return self.result(
                MetricStatus.MISSING_LABEL,
                None,
                f"currency {usage.cost.currency!r} is not USD",
            )
        return self.ok(
            q.value / usage.cost.amount,
            f"{self.quality_metric}={q.value:.3g} / aut.cost={usage.cost.amount} USD "
            f"({usage.cost.kind.value}); opt-in, not a default score",
            quality_metric=self.quality_metric,
            cost_kind=usage.cost.kind.value,
        )


def default_metrics() -> list[Metric]:
    return [
        SchemaValid(),
        GroundTruthConsistency(),
        DuplicateRate(),
        AnswerLeakage(),
        ProvenanceComplete(),
        SplitContamination(),
        GradingSemanticsPreserved(),
        GeneratedUnreviewed(),
        CapabilityCoverage(),
        RecallContamination(),
        TagRelevance(),
        ExpertLabel(
            "construct.expert_validity",
            Dimension.CONSTRUCT_VALIDITY,
            "expert rating (0-1) that tasks measure the intended capability",
            tier=MetricTier.REQUEST,
        ),
        OfflineGradable(),
        ToolCompatibility(),
        ReferenceRunSuccess(),
        VariantDetectionRate("dev"),
        VariantDetectionRate("heldout"),
        ImprovedVariantDetection(),
        WrongDirectionRate(),
        ControlFalseAlarm(),
        ReferenceMeanScore(),
        PinnedSources(),
        RecipeReplayReproducible(),
        StableTaskIds(),
        SelectionRecorded(),
        GenerationRecorded(),
        WallTime(),
        RecordedField("eff.manual_interventions", "manual_interventions", "manual interventions"),
        RecordedField("eff.cost_usd", "cost_usd", "API cost in USD"),
        ExpertLabel(
            "eff.researcher_minutes",
            Dimension.EFFICIENCY,
            "researcher time in minutes (from study logs)",
        ),
        AutWallTime(),
        AutInputTokens(),
        AutOutputTokens(),
        AutTokenSubtotal(),
        AutCost(),
        AutRunComplete(),
        # QualityPerUsd is opt-in via MetricProfile.extra_metrics, not default.
    ]


def compute_metrics(ctx: MetricContext, metrics: list[Metric] | None = None) -> list[MetricResult]:
    """Evaluate metrics in order; later metrics can read earlier results via ``ctx.prior``."""
    out = []
    for m in metrics or default_metrics():
        r = m.evaluate(ctx)
        ctx.prior[r.metric_id] = r
        out.append(r)
    return out
