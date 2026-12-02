"""Variants of the agent under test: declarative, scientist-approved measuring instruments.

A ``Variant`` is a modified copy of the AUT together with a testable hypothesis about it:
"applying <operation> should <degrade|improve|not change> capability <Y>". Kinds:

- ``mutated``: a defect is injected (expected: degrade)
- ``ablated``: a component is removed (expected: degrade, occasionally improve)
- ``improved``: a component is added/enabled or an evolved program used (expected: improve)
- ``neutral``: no-op or cosmetic change; a control for false alarms (expected: none)

Variants are proposed (by ``kestrel.variants.proposer`` or by hand), then approved by a
named scientist. Approvals are logged as ``ManualIntervention`` records in an append-only
log next to the variant file. Only approved variants are run. Held-out variants are never
shown to designers (designers never see any variants; see ``kestrel.designers.base``).
"""

from __future__ import annotations

import datetime as dt
from enum import StrEnum

from pydantic import Field, JsonValue, field_validator, model_validator

from kestrel.models.common import Split, StrictModel, stable_hash

VARIANT_SET_SCHEMA_VERSION = "kestrel.variant_set/v1"


class VariantKind(StrEnum):
    MUTATED = "mutated"
    ABLATED = "ablated"
    IMPROVED = "improved"
    NEUTRAL = "neutral"


class Direction(StrEnum):
    """Expected change of the variant's score relative to the reference agent."""

    DEGRADE = "degrade"
    IMPROVE = "improve"
    NONE = "none"


class ExpectedEffect(StrictModel):
    capability: str | None = Field(
        default=None, description="Capability id/tag expected to change (None for controls)."
    )
    direction: Direction


class OperationAction(StrEnum):
    MUTATION = "mutation"  # ref = builtin mutation id or python:<module>:<attr>
    REMOVE_COMPONENT = "remove_component"
    ENABLE_COMPONENT = "enable_component"
    NOOP = "noop"
    COSMETIC = "cosmetic"  # wording-only change of a prompt component
    EXTERNAL = "external"  # ref identifies an adapter-owned intervention, not a Python import


class VariantOperation(StrictModel):
    action: OperationAction
    component_id: str | None = None
    ref: str | None = None
    params: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _shape(self) -> VariantOperation:
        if self.action in {OperationAction.MUTATION, OperationAction.EXTERNAL} and not self.ref:
            raise ValueError(f"{self.action} operation needs 'ref'")
        needs_component = {
            OperationAction.REMOVE_COMPONENT,
            OperationAction.ENABLE_COMPONENT,
            OperationAction.COSMETIC,
        }
        if self.action in needs_component and not self.component_id:
            raise ValueError(f"{self.action} operation needs 'component_id'")
        return self


class VariantStatus(StrEnum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    REJECTED = "rejected"


_ALLOWED_DIRECTIONS = {
    VariantKind.MUTATED: {Direction.DEGRADE},
    # none = off-target ablation control (component claims no requested capability)
    VariantKind.ABLATED: {Direction.DEGRADE, Direction.IMPROVE, Direction.NONE},
    VariantKind.IMPROVED: {Direction.IMPROVE},
    VariantKind.NEUTRAL: {Direction.NONE},
}


class Variant(StrictModel):
    id: str
    kind: VariantKind
    description: str
    operation: VariantOperation
    expected_effect: ExpectedEffect
    split: Split = Field(description="dev may guide method development; heldout may not.")
    targets: list[str] = Field(
        default_factory=list, description="Capability ids/tags this variant probes."
    )
    rationale: str = ""
    source: str = Field(default="manual", description="proposer id, 'manual', 'suite-manifest'")
    status: VariantStatus = VariantStatus.PROPOSED
    approved_by: str | None = None
    proposal_hash: str | None = Field(
        default=None, description="content_hash() at proposal time; differs if edited."
    )

    @model_validator(mode="after")
    def _consistent(self) -> Variant:
        allowed = _ALLOWED_DIRECTIONS[self.kind]
        if self.expected_effect.direction not in allowed:
            raise ValueError(
                f"variant {self.id}: kind {self.kind} cannot expect direction "
                f"{self.expected_effect.direction} (allowed: {sorted(allowed)})"
            )
        if self.status == VariantStatus.APPROVED and not self.approved_by:
            raise ValueError(f"variant {self.id}: approved variants need 'approved_by'")
        return self

    @property
    def is_control(self) -> bool:
        """Controls expect no change (neutral variants, off-target ablations)."""
        return self.expected_effect.direction == Direction.NONE

    def content_hash(self) -> str:
        """Hash of the scientific content (excludes approval bookkeeping)."""
        keep = self.model_dump(
            mode="json", exclude={"status", "approved_by", "proposal_hash", "source"}
        )
        return "v-" + stable_hash(keep)

    def probes(self, case_tags: set[str]) -> bool:
        """Relevant to a case if its targets or expected capability match the case's tags."""
        cap = self.expected_effect.capability
        return bool(set(self.targets) & case_tags) or (cap is not None and cap in case_tags)


class VariantSet(StrictModel):
    """The approval file a scientist edits (YAML)."""

    schema_version: str = VARIANT_SET_SCHEMA_VERSION
    agent: str
    agent_spec_hash: str | None = None
    proposed_by: str = "manual"
    created: str = Field(default_factory=lambda: dt.datetime.now(dt.UTC).date().isoformat())
    notes: str = ""
    variants: list[Variant] = Field(default_factory=list)

    @field_validator("schema_version")
    @classmethod
    def _version(cls, v: str) -> str:
        if v != VARIANT_SET_SCHEMA_VERSION:
            raise ValueError(f"Unsupported variant set schema {v!r}")
        return v

    @field_validator("variants")
    @classmethod
    def _unique(cls, v: list[Variant]) -> list[Variant]:
        ids = [x.id for x in v]
        if len(ids) != len(set(ids)):
            raise ValueError("variant ids must be unique")
        return v

    def approved(self) -> list[Variant]:
        return [v for v in self.variants if v.status == VariantStatus.APPROVED]

    def by_id(self) -> dict[str, Variant]:
        return {v.id: v for v in self.variants}
