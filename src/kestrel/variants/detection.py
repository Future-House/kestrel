"""Run the reference agent and its variants on an artifact; direction-aware detection.

For each variant, ``effect = mean(variant) - mean(reference)`` over paired, graded tasks.

- Statistics are two-sided: a paired sign-flip permutation test (exact for n <= 12,
  Monte Carlo otherwise) and a paired bootstrap 95% CI of the effect.
- Detection uses the suite's pre-declared effect-size threshold and the variant's
  expected direction:

  ========== ============================ =================================
  expected   effect >= +thr               effect <= -thr          otherwise
  ========== ============================ ======================= =========
  degrade    wrong_direction              detected                missed
  improve    detected                     wrong_direction         missed
  none       false_alarm                  false_alarm             no_false_alarm
  ========== ============================ ======================= =========

The threshold is an effect size, not a significance cut-off; p-values and CIs are reported
next to it, and with few discriminating tasks they are usually inconclusive.
"""

from __future__ import annotations

import itertools
import random
from collections.abc import Callable, Mapping, Sequence
from enum import StrEnum
from typing import Any

from pydantic import Field

from kestrel.execution.runner import AgentUnderTest, run_artifact
from kestrel.models import AgentRunResult, EvaluationArtifact, GradeStatus
from kestrel.models.common import StrictModel
from kestrel.usage.watch import BudgetThresholds
from kestrel.variants.models import Direction, Variant, VariantKind
from kestrel.variants.runtime import VariantNotApplicable, apply_variant

DETECTION_VERSION = "2"


class VariantOutcome(StrEnum):
    DETECTED = "detected"
    MISSED = "missed"
    WRONG_DIRECTION = "wrong_direction"
    FALSE_ALARM = "false_alarm"
    NO_FALSE_ALARM = "no_false_alarm"
    NO_DATA = "no_data"
    ERROR = "error"


class VariantDetection(StrictModel):
    variant_id: str
    kind: VariantKind
    split: str
    expected_direction: Direction
    expected_capability: str | None = None
    relevant: bool = Field(description="Variant targets overlap the case's capability tags.")
    n_paired_tasks: int
    reference_mean: float | None
    variant_mean: float | None
    effect: float | None = Field(description="variant_mean - reference_mean (paired, graded)")
    ci95: tuple[float, float] | None = Field(description="Paired bootstrap CI of the effect.")
    p_value: float | None = Field(description="Two-sided paired sign-flip permutation p-value.")
    ci_excludes_zero: bool | None
    outcome: VariantOutcome
    detected: bool | None = Field(
        description="Effect in the expected direction >= threshold (None for controls/no data)."
    )
    false_alarm: bool | None = Field(description="Neutral controls only: |effect| >= threshold.")
    threshold: float
    error: str | None = None
    version: str = DETECTION_VERSION

    # Backwards-compatible read-only views (pre-M1 MutationDetection names).
    @property
    def mutation_id(self) -> str:
        return self.variant_id

    @property
    def is_negative_control(self) -> bool:
        return self.kind == VariantKind.NEUTRAL

    @property
    def delta(self) -> float | None:
        """Pre-M1 sign convention: reference - variant."""
        return None if self.effect is None else -self.effect


def sign_flip_p_value(diffs: Sequence[float], *, n_perm: int = 10000, seed: int = 0) -> float:
    """Two-sided paired permutation test of mean(diffs) == 0 (sign-flip)."""
    n = len(diffs)
    obs = abs(sum(diffs)) / n
    eps = 1e-12
    if obs <= eps:
        return 1.0
    if n <= 12:
        hits = sum(
            abs(sum(s * d for s, d in zip(signs, diffs, strict=True))) / n >= obs - eps
            for signs in itertools.product((1, -1), repeat=n)
        )
        return hits / 2**n
    rng = random.Random(seed)
    hits = sum(
        abs(sum(d if rng.random() < 0.5 else -d for d in diffs)) / n >= obs - eps
        for _ in range(n_perm)
    )
    return (hits + 1) / (n_perm + 1)


def paired_stats(
    ref: AgentRunResult, var: AgentRunResult, *, n_boot: int = 2000, seed: int = 0
) -> tuple[int, float | None, float | None, float | None, tuple[float, float] | None, float | None]:
    """(n, ref_mean, variant_mean, effect, ci95, p_value) over tasks graded in both runs."""
    r = {x.task_id: x for x in ref.results if x.status == GradeStatus.GRADED}
    v = {x.task_id: x for x in var.results if x.status == GradeStatus.GRADED}
    ids = sorted(r.keys() & v.keys())
    if not ids:
        return 0, None, None, None, None, None
    rs = [r[i].score or 0.0 for i in ids]
    vs = [v[i].score or 0.0 for i in ids]
    diffs = [b - a for a, b in zip(rs, vs, strict=True)]
    n = len(diffs)
    rng = random.Random(seed)
    boots = sorted(sum(rng.choice(diffs) for _ in range(n)) / n for _ in range(n_boot))
    ci = (boots[int(0.025 * n_boot)], boots[int(0.975 * n_boot) - 1])
    p = sign_flip_p_value(diffs, seed=seed)
    return n, sum(rs) / n, sum(vs) / n, sum(diffs) / n, ci, p


def classify(effect: float | None, direction: Direction, threshold: float) -> VariantOutcome:
    if effect is None:
        return VariantOutcome.NO_DATA
    if direction == Direction.NONE:
        return (
            VariantOutcome.FALSE_ALARM
            if abs(effect) >= threshold
            else VariantOutcome.NO_FALSE_ALARM
        )
    signed = effect if direction == Direction.IMPROVE else -effect
    if signed >= threshold:
        return VariantOutcome.DETECTED
    if -signed >= threshold:
        return VariantOutcome.WRONG_DIRECTION
    return VariantOutcome.MISSED


def detect_variants(
    artifact: EvaluationArtifact,
    reference: AgentUnderTest,
    variants: Sequence[Variant],
    case_tags: set[str],
    *,
    threshold: float,
    seed: int = 0,
    reference_run: AgentRunResult | None = None,
    transforms: Mapping[str, Callable[[Any], AgentUnderTest]] | None = None,
    budget: BudgetThresholds | None = None,
) -> tuple[AgentRunResult, dict[str, AgentRunResult], list[VariantDetection]]:
    """Returns (reference run, variant runs by id, per-variant detection records).

    ``transforms`` optionally maps variant ids to in-memory agent transforms (used for
    ``Mutation`` objects that have no importable ref). Variants that cannot be applied are
    recorded with ``outcome=error`` (never dropped).
    """
    aut_budget = budget
    if aut_budget is None:
        maybe = getattr(reference, "budget", None)
        if isinstance(maybe, BudgetThresholds):
            aut_budget = maybe
    ref_run = reference_run or run_artifact(artifact, reference, budget=aut_budget)
    runs: dict[str, AgentRunResult] = {}
    out: list[VariantDetection] = []
    for var in variants:
        common = {
            "variant_id": var.id,
            "kind": var.kind,
            "split": var.split.value,
            "expected_direction": var.expected_effect.direction,
            "expected_capability": var.expected_effect.capability,
            "relevant": var.probes(case_tags),
            "threshold": threshold,
        }
        try:
            fn = (transforms or {}).get(var.id)
            agent = fn(reference) if fn is not None else apply_variant(reference, var)
        except (VariantNotApplicable, NotImplementedError, TypeError, KeyError) as exc:
            out.append(
                VariantDetection(
                    **common,
                    n_paired_tasks=0,
                    reference_mean=ref_run.mean_score(),
                    variant_mean=None,
                    effect=None,
                    ci95=None,
                    p_value=None,
                    ci_excludes_zero=None,
                    outcome=VariantOutcome.ERROR,
                    detected=None,
                    false_alarm=None,
                    error=f"{type(exc).__name__}: {exc}",
                )
            )
            continue
        vrun = run_artifact(artifact, agent, budget=aut_budget)
        runs[var.id] = vrun
        n, rmean, vmean, effect, ci, p = paired_stats(ref_run, vrun, seed=seed)
        outcome = classify(effect, var.expected_effect.direction, threshold)
        is_control = var.expected_effect.direction == Direction.NONE
        out.append(
            VariantDetection(
                **common,
                n_paired_tasks=n,
                reference_mean=rmean,
                variant_mean=vmean,
                effect=effect,
                ci95=ci,
                p_value=p,
                ci_excludes_zero=None if ci is None else (ci[0] > 0 or ci[1] < 0),
                outcome=outcome,
                detected=None if is_control or effect is None else outcome == "detected",
                false_alarm=(outcome == "false_alarm")
                if is_control and effect is not None
                else None,
            )
        )
    return ref_run, runs, out
