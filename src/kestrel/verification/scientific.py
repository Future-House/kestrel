"""Bounded scientific checks over captured artifacts; no execution or source lookup."""

import hashlib
import json
import math
from collections.abc import Mapping
from decimal import MAX_EMAX, MIN_EMIN, ROUND_CEILING, Context, Decimal
from typing import Annotated, BinaryIO

from pydantic import Field, FiniteFloat, TypeAdapter, field_validator, model_validator

from kestrel.models.common import StrictModel
from kestrel.models.evidence import EvaluationEvidence, EvidenceRef, EvidenceStatus
from kestrel.variants.detection import VariantDetection, VariantOutcome, classify
from kestrel.variants.models import Direction
from kestrel.verification import (
    NumericComparison,
    Result,
    Status,
    StreamingVerifier,
    Text,
    Verifier,
    VerifierSpec,
)


class ReportedMeasurement(StrictModel):
    """A reported point measurement, not an intervention contrast or rounded estimate."""

    construct_id: Text
    measurement_id: Text
    value: FiniteFloat
    unit: Text
    outcome: EvidenceRef


def _identity(inputs: Mapping[str, BinaryIO]) -> Result:
    limit = 1_048_576
    identity = inputs["identity"].read(limit + 1)
    if len(identity) > limit:
        return Result(status=Status.ERROR, detail="The identity declaration exceeds 1 MiB.")
    ref = EvidenceRef.model_validate_json(identity)
    actual = "sha256:" + hashlib.file_digest(inputs["artifact"], "sha256").hexdigest()
    if actual == ref.sha256:
        return Result(status=Status.PASSED, detail="Captured bytes match the declared SHA-256.")
    return Result(
        status=Status.FAILED,
        detail="Captured bytes differ from the declared SHA-256.",
        next_action="Recover the intended version or explicitly document and repin the change.",
    )


def _measurement(inputs: Mapping[str, bytes]) -> Result:
    record = EvaluationEvidence.model_validate_json(inputs["measurement"])
    report = ReportedMeasurement.model_validate_json(inputs["reported"])
    if record.status != EvidenceStatus.ASSESSED:
        return Result(
            status=Status.UNVERIFIED,
            detail=f"Underlying measurement is {record.status.value}: {record.detail}",
            next_action="Obtain an assessed measurement before reporting a measured value.",
        )
    if record.reference is not None:
        return Result(
            status=Status.NOT_APPLICABLE,
            detail="This check covers point measurements, not subject-reference contrasts.",
            next_action="Use a contrast-specific check retaining both arms and their conditions.",
        )
    mismatches = [
        name
        for name in ("construct_id", "measurement_id", "value", "unit")
        if getattr(report, name) != getattr(record, name)
    ]
    if report.outcome != record.subject.outcome:
        mismatches.append("outcome")
    captured_digest = "sha256:" + hashlib.sha256(inputs["artifact"]).hexdigest()
    if captured_digest != record.subject.outcome.sha256:
        mismatches.append("captured outcome digest")
    if mismatches:
        return Result(
            status=Status.FAILED,
            detail=f"Reported fields differ from the measurement: {', '.join(mismatches)}.",
            next_action="Correct the report or supply the intended measurement with its units.",
        )
    return Result(
        status=Status.PASSED,
        detail="Reported fields match the measurement and captured outcome digest.",
    )


class PlannedControl(StrictModel):
    variant_id: Text
    direction: Direction


class ControlPlan(StrictModel):
    """Selected expected responses; custody and prespecification require external review."""

    construct_id: Text
    rationale: Text
    threshold: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    controls: Annotated[list[PlannedControl], Field(min_length=2)]

    @model_validator(mode="after")
    def coverage(self) -> "ControlPlan":
        if len({c.variant_id for c in self.controls}) != len(self.controls):
            raise ValueError("control IDs must be unique")
        directions = {c.direction for c in self.controls}
        if Direction.NONE not in directions or directions == {Direction.NONE}:
            raise ValueError("include a directional control and a neutral control")
        return self


def _controls(inputs: Mapping[str, bytes]) -> Result:
    plan = ControlPlan.model_validate_json(inputs["control_plan"])
    records = TypeAdapter(list[VariantDetection]).validate_json(inputs["control_results"])
    by_id = {r.variant_id: r for r in records}
    if len(by_id) != len(records):
        raise ValueError("duplicate control result IDs")
    missing = [c.variant_id for c in plan.controls if c.variant_id not in by_id]
    failures, errors, no_data, review = [], [], [], []
    for control in plan.controls:
        r = by_id.get(control.variant_id)
        if r is None:
            continue
        if r.outcome == VariantOutcome.ERROR or r.error is not None:
            errors.append(control.variant_id)
            continue
        if r.threshold != plan.threshold or r.expected_direction != control.direction:
            failures.append(control.variant_id)
            continue
        if r.effect is None or r.n_paired_tasks == 0:
            no_data.append(control.variant_id)
            continue
        if r.n_paired_tasks < 0 or not math.isfinite(r.effect):
            raise ValueError("invalid paired count or effect")
        if control.direction != Direction.NONE and not r.relevant:
            review.append(control.variant_id)
            continue
        outcome = classify(r.effect, control.direction, plan.threshold)
        if r.outcome != outcome or outcome not in (
            VariantOutcome.DETECTED,
            VariantOutcome.NO_FALSE_ALARM,
        ):
            failures.append(control.variant_id)
    if errors:
        return Result(
            status=Status.ERROR,
            detail=f"Control execution errors: {', '.join(errors)}.",
            next_action="Repair control execution and retain the failed run before rerunning.",
        )
    if failures:
        return Result(
            status=Status.FAILED,
            detail=f"Declared control response contract violated: {', '.join(failures)}.",
            next_action="Inspect grader, intervention and threshold; retain unexpected responses.",
        )
    if missing or no_data:
        return Result.missing_evidence(
            detail=f"Missing control results or paired data: {', '.join(missing + no_data)}.",
            next_action="Supply all planned control results with paired graded observations.",
        )
    if review:
        return Result(
            status=Status.REQUIRES_REVIEW,
            detail=f"Directional controls declared irrelevant: {', '.join(review)}.",
            next_action="Review whether these interventions probe the intended construct.",
        )
    return Result(
        status=Status.PASSED,
        detail=f"All {len(plan.controls)} planned responses meet the declared effect threshold.",
    )


class ReproductionMetric(StrictModel):
    name: Text
    path: Annotated[list[Text], Field(min_length=1)]
    absolute_tolerance: Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]

    @field_validator("absolute_tolerance")
    @classmethod
    def within_audit_range(cls, value: Decimal) -> Decimal:
        if not math.isfinite(value):
            raise ValueError("Tolerance exceeds the finite range of the audit record.")
        return value


def _decimal_json(data: bytes) -> object:
    return json.loads(data, parse_float=Decimal, parse_int=Decimal, parse_constant=Decimal)


def _within_tolerance(left: Decimal, right: Decimal, tolerance: Decimal) -> bool:
    # The tolerance is representable in this context. Rounding the nonnegative difference
    # upward preserves the inclusive comparison without allocating digits for exponent gaps.
    context = Context(
        prec=len(tolerance.as_tuple().digits), rounding=ROUND_CEILING, Emin=MIN_EMIN, Emax=MAX_EMAX
    )
    return context.subtract(max(left, right), min(left, right)) <= tolerance


def _numeric_reproduction(inputs: Mapping[str, bytes]) -> Result:
    metrics = TypeAdapter(Annotated[list[ReproductionMetric], Field(min_length=1)]).validate_python(
        _decimal_json(inputs["metrics"])
    )
    names = {metric.name for metric in metrics}
    if len(names) != len(metrics):
        raise ValueError("Metric names must be unique.")
    reported = _decimal_json(inputs["reported"])
    reproduced = _decimal_json(inputs["reproduced"])
    mismatches = []
    missing = []
    comparisons = []
    for metric in metrics:
        try:
            values = []
            for source in (reported, reproduced):
                value = source
                for field in metric.path:
                    value = value[field]
                if not isinstance(value, Decimal) or not math.isfinite(value):
                    raise ValueError("Expected finite numeric metric.")
                values.append(value)
        except (KeyError, TypeError, ValueError, OverflowError):
            missing.append(metric.name)
            continue
        reported_value, reproduced_value = values
        within_tolerance = _within_tolerance(
            reported_value, reproduced_value, metric.absolute_tolerance
        )
        # NumericComparison retains its legacy JSON number fields for saved audit consumers.
        comparisons.append(
            NumericComparison(
                name=metric.name,
                reported=float(reported_value),
                reproduced=float(reproduced_value),
                absolute_tolerance=float(metric.absolute_tolerance),
                within_tolerance=within_tolerance,
            )
        )
        if not within_tolerance:
            mismatches.append(metric.name)
    if mismatches:
        detail = f"Outside tolerance: {', '.join(mismatches)}."
        if missing:
            detail += f" Missing numeric evidence: {', '.join(missing)}."
        return Result(status=Status.FAILED, detail=detail, comparisons=comparisons)
    if missing:
        return Result.missing_evidence(
            detail=f"Missing numeric evidence: {', '.join(missing)}.",
            comparisons=comparisons,
        )
    return Result(
        status=Status.PASSED,
        detail="All listed metrics reproduced within tolerance.",
        comparisons=comparisons,
    )


SCIENTIFIC: Mapping[str, VerifierSpec] = {
    "numeric_reproduction/v1": Verifier(
        "deterministic",
        ("reported", "reproduced", "metrics"),
        "Compares named numeric values within stated tolerances. Independence of the rerun "
        "and validity of the analysis require separate review.",
        _numeric_reproduction,
    ),
    "artifact_identity/v1": StreamingVerifier(
        "deterministic",
        ("identity", "artifact"),
        "Byte identity only; the supplied URI is not resolved. Does not establish authenticity, "
        "source existence at that URI, provenance completeness or reproducibility.",
        _identity,
    ),
    "measurement_correspondence/v1": Verifier(
        "deterministic",
        ("measurement", "reported", "artifact"),
        "Exact point-value and unit-label correspondence to supplied EvaluationEvidence only; "
        "does not recompute results, open outcome URIs, validate units dimensionally, assess "
        "uncertainty or establish construct validity. "
        "Rounded or converted reports need another check.",
        _measurement,
    ),
    "control_responses/v1": Verifier(
        "deterministic",
        ("control_plan", "control_results"),
        "Uses existing variant effect-size classification on declared results, not a significance "
        "test. Does not establish intervention activation, independent labels, plan timing, "
        "statistical calibration or generalization. Only planned controls are assessed; other "
        "results are retained in captured evidence but not assessed.",
        _controls,
    ),
}
