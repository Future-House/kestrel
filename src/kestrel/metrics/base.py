"""Versioned, per-dimension metric framework.

Each metric declares a dimension, a version, and a *method*:
  - ``objective``: deterministic check of artifact structure or execution outcome
  - ``heuristic``: deterministic but proxy-based (e.g. tag overlap); interpret with care
  - ``expert``: requires a human label; reported as ``missing_label`` when absent
  - ``llm_judge``: reserved; none are implemented in v1
and a *tier*: ``core`` (fixed, always reported), ``request`` (parameterized by the design
request), or ``user`` (chosen by the scientist: variants, profile metrics, acceptance criteria).
No metric fabricates a value it cannot compute. Scores are never collapsed into a single
number unless an explicit ``AggregationPolicy`` is supplied.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import StrEnum

from pydantic import Field

from kestrel.datasets.pool import TaskPool
from kestrel.models import (
    AgentRunResult,
    DesignOutcome,
    DesignRequest,
    EvaluationArtifact,
    MetricResult,
    MetricStatus,
    MetricTier,
)
from kestrel.models.common import StrictModel
from kestrel.variants.detection import VariantDetection


class Dimension(StrEnum):
    CONSTRUCT_VALIDITY = "construct_validity"
    DIAGNOSTIC_SENSITIVITY = "diagnostic_sensitivity"
    INTEGRITY = "integrity"
    EXECUTABILITY = "executability"
    EFFICIENCY = "researcher_efficiency"
    RESOURCE_USE = "resource_use"
    REPRODUCIBILITY = "reproducibility"


@dataclass
class MetricContext:
    request: DesignRequest
    outcome: DesignOutcome
    artifact: EvaluationArtifact | None
    schema_errors: list[str] = field(default_factory=list)
    pools: dict[str, TaskPool] = field(default_factory=dict)
    reference_run: AgentRunResult | None = None
    detections: list[VariantDetection] | None = None
    expert_labels: dict[str, float] = field(default_factory=dict)
    # Results of metrics computed earlier in the same pass (for threshold/criterion checks).
    prior: dict[str, MetricResult] = field(default_factory=dict)
    # Offline re-replay of the artifact's recipe (``kestrel.recipes.verifier.check_replay``);
    # None when the caller did not attempt one.
    recipe_replay: dict | None = None


class Metric(ABC):
    id: str
    version: str = "1"
    dimension: Dimension
    tier: MetricTier = MetricTier.CORE
    method: str = "objective"
    higher_is_better: bool | None = True
    needs_artifact: bool = True

    def result(
        self, status: MetricStatus, value: float | None = None, detail: str = "", **evidence
    ) -> MetricResult:
        return MetricResult(
            metric_id=self.id,
            metric_version=self.version,
            dimension=self.dimension.value,
            tier=self.tier,
            method=self.method,
            status=status,
            value=value,
            higher_is_better=self.higher_is_better,
            detail=detail,
            evidence=evidence,
        )

    def ok(self, value: float, detail: str = "", **evidence) -> MetricResult:
        return self.result(MetricStatus.COMPUTED, float(value), detail, **evidence)

    def na(self, detail: str) -> MetricResult:
        return self.result(MetricStatus.NOT_APPLICABLE, None, detail)

    def evaluate(self, ctx: MetricContext) -> MetricResult:
        if self.needs_artifact and ctx.artifact is None:
            return self.na(f"no artifact (designer status: {ctx.outcome.status})")
        try:
            return self.compute(ctx)
        except Exception as exc:
            return self.result(MetricStatus.ERROR, None, f"{type(exc).__name__}: {exc}")

    @abstractmethod
    def compute(self, ctx: MetricContext) -> MetricResult: ...


class AggregationPolicy(StrictModel):
    """Explicit, opt-in aggregation. Only metrics in [0, 1] may be included."""

    name: str
    weights: dict[str, float]
    invert: list[str] = Field(default_factory=list, description="Metrics aggregated as 1 - value.")
    on_missing: str = Field("skip", description="'skip' (renormalize) or 'null' (result is None)")

    def aggregate(self, results: list[MetricResult]) -> tuple[float | None, dict]:
        by_id = {r.metric_id: r for r in results}
        used, missing, total, wsum = [], [], 0.0, 0.0
        for mid, w in self.weights.items():
            r = by_id.get(mid)
            if r is None or r.status != MetricStatus.COMPUTED or r.value is None:
                missing.append(mid)
                continue
            if not 0.0 <= r.value <= 1.0:
                raise ValueError(f"Cannot aggregate {mid}: value {r.value} outside [0, 1]")
            v = 1.0 - r.value if mid in self.invert else r.value
            total += w * v
            wsum += w
            used.append(mid)
        if (missing and self.on_missing == "null") or wsum == 0:
            return None, {"used": used, "missing": missing}
        return total / wsum, {"used": used, "missing": missing}
