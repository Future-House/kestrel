"""Versioned, post-run evaluation evidence. Records never become grades or metrics."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, FiniteFloat, JsonValue, StringConstraints, model_validator

from kestrel.models.common import StrictModel, canonical_json, sha256_text

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Digest = Annotated[str, Field(pattern=r"^sha256:[a-f0-9]{64}$")]
Confidence = Annotated[float, Field(gt=0, lt=1)]


class EvidenceKind(StrEnum):
    OBSERVABILITY = "observability"
    BEHAVIORAL = "behavioral"
    ATTRIBUTION = "attribution"
    MECHANISTIC_CORRELATIONAL = "mechanistic_correlational"
    MECHANISTIC_CAUSAL = "mechanistic_causal"


MECHANISTIC_KINDS = frozenset(
    {EvidenceKind.MECHANISTIC_CORRELATIONAL, EvidenceKind.MECHANISTIC_CAUSAL}
)


class EvidenceStatus(StrEnum):
    ASSESSED = "assessed"
    UNASSESSED = "unassessed"
    UNAVAILABLE = "unavailable"
    UNSUPPORTED = "unsupported"
    FAILED = "failed"


class EvidenceRef(StrictModel):
    """Reference to immutable bytes; import does not open the URI or attest its contents."""

    uri: Text
    sha256: Digest


class EvidenceSubject(StrictModel):
    system_id: Text
    outcome: EvidenceRef
    checkpoint: Text | None = None
    conditions: dict[str, JsonValue] = Field(
        description="Protocol conditions for this arm, excluding declared factors under test."
    )


class Interval(StrictModel):
    lower: FiniteFloat
    upper: FiniteFloat
    level: Confidence
    method: Text

    @model_validator(mode="after")
    def _ordered(self) -> Interval:
        if self.lower > self.upper:
            raise ValueError("interval lower bound exceeds upper bound")
        return self


class EvaluationEvidence(StrictModel):
    """One external measurement, or a signed contrast (subject minus reference)."""

    schema_version: Literal["kestrel.evaluation_evidence/v1"] = "kestrel.evaluation_evidence/v1"
    evaluation: EvidenceRef
    construct_id: Text
    measurement_id: Text
    kind: EvidenceKind
    status: EvidenceStatus
    subject: EvidenceSubject
    reference: EvidenceSubject | None = None
    variant_hash: str | None = Field(
        default=None,
        pattern=r"^v-[a-f0-9]{16}$",
        description="Variant.content_hash() when reporting an intervention contrast.",
    )
    method: Text
    tool: Text
    tool_version: Text
    provenance: list[EvidenceRef] = Field(min_length=1, description="Probe report, code or data.")
    limitations: list[Text] = Field(min_length=1)
    detail: Text | None = Field(default=None, description="Reason a measurement is not assessed.")
    value: FiniteFloat | None = None
    unit: Text
    uncertainty: Interval | None = None
    policy_sha256: Digest | None = Field(default=None, description="Registered policy digest.")

    @model_validator(mode="after")
    def _measurement(self) -> EvaluationEvidence:
        if self.status == EvidenceStatus.ASSESSED:
            if self.value is None:
                raise ValueError("assessed evidence needs a value")
            if self.kind in MECHANISTIC_KINDS:
                for arm in (self.subject, self.reference):
                    if arm is not None and (arm.checkpoint is None or not arm.conditions):
                        raise ValueError(
                            "assessed mechanistic evidence needs checkpoints and conditions"
                        )
        elif self.value is not None or self.uncertainty is not None or self.detail is None:
            raise ValueError("unassessed evidence needs a reason and cannot carry results")
        if self.variant_hash is not None and self.reference is None:
            raise ValueError("an intervention contrast needs a reference outcome")
        return self

    def conditions_match(self) -> bool:
        return (
            self.reference is not None
            and bool(self.subject.conditions)
            and canonical_json(self.subject.conditions) == canonical_json(self.reference.conditions)
        )


class DecisionEndpoint(StrictModel):
    measurement_id: Text
    unit: Text
    method: Text
    tool: Text
    tool_version: Text
    interval_method: Text
    conditions: dict[str, JsonValue] = Field(min_length=1)
    margin: Annotated[float, Field(gt=0, allow_inf_nan=False)]

    def matches(self, record: EvaluationEvidence, level: float) -> bool:
        interval = record.uncertainty
        return (
            record.measurement_id == self.measurement_id
            and record.unit == self.unit
            and record.method == self.method
            and record.tool == self.tool
            and record.tool_version == self.tool_version
            and canonical_json(record.subject.conditions) == canonical_json(self.conditions)
            and interval is not None
            and interval.method == self.interval_method
            and interval.level == level
        )


class SecondaryDecision(StrEnum):
    NO_COMPARABLE_PRIMARY = "no_comparable_primary"
    PRIMARY_EQUIVALENCE_NOT_ESTABLISHED = "primary_equivalence_not_established"
    NO_COMPARABLE_SECONDARY = "no_comparable_secondary"
    SECONDARY_EQUIVALENCE_ESTABLISHED = "secondary_equivalence_established"
    INCONCLUSIVE_SECONDARY = "inconclusive_secondary"
    PREFER_SUBJECT = "prefer_subject"
    PREFER_REFERENCE = "prefer_reference"


class SecondaryDecisionPolicy(StrictModel):
    """An opt-in pairwise policy for a single construct and independently justified endpoint."""

    schema_version: Literal["kestrel.secondary_decision_policy/v1"] = (
        "kestrel.secondary_decision_policy/v1"
    )
    evaluation: EvidenceRef
    construct_id: Text
    subject_id: Text
    reference_id: Text
    primary: DecisionEndpoint
    secondary: DecisionEndpoint
    secondary_kind: Literal[EvidenceKind.MECHANISTIC_CORRELATIONAL, EvidenceKind.MECHANISTIC_CAUSAL]
    secondary_direction: Literal["higher", "lower"]
    confidence_level: Confidence
    relevance_rationale: Text
    independence_rationale: Text

    @model_validator(mode="after")
    def _distinct(self) -> SecondaryDecisionPolicy:
        if self.subject_id == self.reference_id:
            raise ValueError("subject and reference systems must be distinct")
        if self.primary.measurement_id == self.secondary.measurement_id:
            raise ValueError("primary and secondary endpoints must be distinct")
        return self

    def digest(self) -> str:
        return sha256_text(canonical_json(self.model_dump(mode="json")))

    def decide(
        self, primary: EvaluationEvidence, secondary: EvaluationEvidence | None = None
    ) -> SecondaryDecision:
        """Use supplied intervals; provenance, independence and prespecification require audit."""
        digest = self.digest()

        def eligible(record: EvaluationEvidence, endpoint: DecisionEndpoint) -> bool:
            return (
                record.evaluation == self.evaluation
                and record.construct_id == self.construct_id
                and record.status == EvidenceStatus.ASSESSED
                and record.policy_sha256 == digest
                and record.conditions_match()
                and endpoint.matches(record, self.confidence_level)
            )

        p = primary.uncertainty
        if (
            primary.kind != EvidenceKind.BEHAVIORAL
            or primary.reference is None
            or primary.subject.system_id != self.subject_id
            or primary.reference.system_id != self.reference_id
            or p is None
            or not eligible(primary, self.primary)
        ):
            return SecondaryDecision.NO_COMPARABLE_PRIMARY
        if p.lower < -self.primary.margin or p.upper > self.primary.margin:
            return SecondaryDecision.PRIMARY_EQUIVALENCE_NOT_ESTABLISHED
        if (
            secondary is None
            or secondary.kind != self.secondary_kind
            or not eligible(secondary, self.secondary)
            or secondary.reference is None
            or (primary.subject.system_id, primary.subject.outcome)
            != (secondary.subject.system_id, secondary.subject.outcome)
            or (primary.reference.system_id, primary.reference.outcome)
            != (secondary.reference.system_id, secondary.reference.outcome)
            or primary.variant_hash != secondary.variant_hash
            or (
                primary.subject.checkpoint is not None
                and primary.subject.checkpoint != secondary.subject.checkpoint
            )
            or (
                primary.reference.checkpoint is not None
                and primary.reference.checkpoint != secondary.reference.checkpoint
            )
            or (s := secondary.uncertainty) is None
        ):
            return SecondaryDecision.NO_COMPARABLE_SECONDARY
        lo, hi = (
            (s.lower, s.upper) if self.secondary_direction == "higher" else (-s.upper, -s.lower)
        )
        if lo > self.secondary.margin:
            return SecondaryDecision.PREFER_SUBJECT
        if hi < -self.secondary.margin:
            return SecondaryDecision.PREFER_REFERENCE
        if -self.secondary.margin <= lo and hi <= self.secondary.margin:
            return SecondaryDecision.SECONDARY_EQUIVALENCE_ESTABLISHED
        return SecondaryDecision.INCONCLUSIVE_SECONDARY
