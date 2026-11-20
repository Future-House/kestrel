"""Constrained improvement vs a working reference arm.

Distinct from variant detection (``variants/detection.py``), which asks whether quality
moved in an expected direction. This module asks whether a candidate stays within ε of a
reference score **and** uses strictly less cost and/or wall time.

There is no default efficiency x quality product. A working reference is not scientific gold.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum

from pydantic import Field, model_validator

from kestrel.models.common import StrictModel
from kestrel.models.handoff import RESOURCE_FIELDS, ResourceField
from kestrel.models.results import AgentRunResult
from kestrel.models.usage import UsageSnapshot

NON_INFERIORITY_SCHEMA_VERSION = "kestrel.non_inferiority/v1"


class NonInferiorityOutcome(StrEnum):
    ACCEPTED = "accepted"
    REJECTED_QUALITY = "rejected_quality"
    REJECTED_RESOURCE = "rejected_resource"
    NO_DATA = "no_data"


class NonInferiorityDecision(StrictModel):
    schema_version: str = NON_INFERIORITY_SCHEMA_VERSION
    outcome: NonInferiorityOutcome
    epsilon: float
    reference_score: float | None = None
    candidate_score: float | None = None
    reference_cost: float | None = None
    candidate_cost: float | None = None
    reference_elapsed_seconds: float | None = None
    candidate_elapsed_seconds: float | None = None
    resource: list[str] = Field(default_factory=list)
    notes: str = ""

    @model_validator(mode="after")
    def _version(self) -> NonInferiorityDecision:
        if self.schema_version != NON_INFERIORITY_SCHEMA_VERSION:
            raise ValueError(
                f"unsupported non_inferiority schema {self.schema_version!r}; "
                f"expected {NON_INFERIORITY_SCHEMA_VERSION}"
            )
        return self


def _cost_amount(usage: UsageSnapshot | None) -> float | None:
    if usage is None or usage.cost is None:
        return None
    return usage.cost.amount


def _elapsed(usage: UsageSnapshot | None) -> float | None:
    if usage is None:
        return None
    return usage.elapsed_seconds


def decide_from_scores(
    *,
    reference_score: float | None,
    candidate_score: float | None,
    reference_usage: UsageSnapshot | None,
    candidate_usage: UsageSnapshot | None,
    epsilon: float,
    resource: Sequence[str] | None = None,
) -> NonInferiorityDecision:
    """Compare one candidate arm to a reference. ``epsilon`` has no silent default."""
    if epsilon < 0:
        raise ValueError("epsilon must be >= 0")
    fields: list[str]
    if resource is None:
        fields = list(RESOURCE_FIELDS)
    else:
        fields = []
        for name in resource:
            if name not in RESOURCE_FIELDS:
                raise ValueError(
                    f"unknown resource field {name!r}; expected one of {list(RESOURCE_FIELDS)}"
                )
            if name not in fields:
                fields.append(name)
        if not fields:
            raise ValueError("resource must list at least one of cost, elapsed_seconds")

    ref_cost = _cost_amount(reference_usage)
    cand_cost = _cost_amount(candidate_usage)
    ref_elapsed = _elapsed(reference_usage)
    cand_elapsed = _elapsed(candidate_usage)
    common = {
        "epsilon": epsilon,
        "reference_score": reference_score,
        "candidate_score": candidate_score,
        "reference_cost": ref_cost,
        "candidate_cost": cand_cost,
        "reference_elapsed_seconds": ref_elapsed,
        "candidate_elapsed_seconds": cand_elapsed,
        "resource": fields,
    }

    if reference_score is None or candidate_score is None:
        return NonInferiorityDecision(
            outcome=NonInferiorityOutcome.NO_DATA,
            notes="score is null on the reference or candidate; not a quality pass",
            **common,
        )
    if candidate_score < reference_score - epsilon:
        return NonInferiorityDecision(
            outcome=NonInferiorityOutcome.REJECTED_QUALITY,
            notes=(
                f"candidate score {candidate_score} < reference {reference_score} minus "
                f"epsilon {epsilon}"
            ),
            **common,
        )

    if reference_usage is None or candidate_usage is None:
        return NonInferiorityDecision(
            outcome=NonInferiorityOutcome.NO_DATA,
            notes="usage is null on the reference or candidate; never treated as cheaper",
            **common,
        )

    missing: list[str] = []
    not_cheaper: list[str] = []
    for name in fields:
        field: ResourceField = "cost" if name == "cost" else "elapsed_seconds"
        if field == "cost":
            rv, cv = ref_cost, cand_cost
        else:
            rv, cv = ref_elapsed, cand_elapsed
        if rv is None or cv is None:
            missing.append(field)
            continue
        if not (cv < rv):
            not_cheaper.append(field)

    if missing:
        return NonInferiorityDecision(
            outcome=NonInferiorityOutcome.NO_DATA,
            notes=("null resource field(s) " + ", ".join(missing) + "; never treated as cheaper"),
            **common,
        )
    if not_cheaper:
        return NonInferiorityDecision(
            outcome=NonInferiorityOutcome.REJECTED_RESOURCE,
            notes="candidate is not strictly lower on " + ", ".join(not_cheaper),
            **common,
        )
    return NonInferiorityDecision(
        outcome=NonInferiorityOutcome.ACCEPTED,
        notes="quality within epsilon and requested resources strictly lower",
        **common,
    )


def decide_non_inferiority(
    reference: AgentRunResult,
    candidate: AgentRunResult,
    *,
    epsilon: float,
    resource: Sequence[str] | None = None,
) -> NonInferiorityDecision:
    """Compare ``AgentRunResult`` arms. Does not combine quality with 1/cost."""
    return decide_from_scores(
        reference_score=reference.mean_score(),
        candidate_score=candidate.mean_score(),
        reference_usage=reference.usage,
        candidate_usage=candidate.usage,
        epsilon=epsilon,
        resource=resource,
    )
