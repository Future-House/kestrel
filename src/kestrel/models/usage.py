"""Provider-neutral resource measurements for an agent-under-test run.

This is **not** the builder's ``BuilderBudget`` / ``BudgetMeter`` (those meter the evaluation
designer). Unknown counts are ``None``, never coerced to zero. Nested models reject extra
fields. Schema: ``kestrel.usage_snapshot/v1``.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import Field, JsonValue, model_validator

from kestrel.models.common import StrictModel

USAGE_SNAPSHOT_SCHEMA_VERSION = "kestrel.usage_snapshot/v1"
USAGE_SUPPLEMENT_SCHEMA_VERSION = "kestrel.usage_supplement/v1"


class UsageScope(StrEnum):
    RUN = "run"
    TASK = "task"
    STAGE = "stage"
    EXECUTION = "execution"


class UsageSource(StrEnum):
    """How the numbers were obtained. Do not mix these without recording ``mixed``."""

    PROVIDER_OBSERVED = "provider_observed"
    PROVIDER_ESTIMATE = "provider_estimate"
    SQL = "sql"
    INDEPENDENT_INVOICE = "independent_invoice"
    CLIENT_WALL_CLOCK = "client_wall_clock"
    SYNTHETIC_FIXTURE = "synthetic_fixture"
    MIXED = "mixed"
    UNKNOWN = "unknown"


class Completeness(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    UNKNOWN = "unknown"


class ChildOverlap(StrEnum):
    """Whether parent totals already include child/subagent work."""

    DISJOINT = "disjoint"
    OVERLAPPING = "overlapping"
    UNKNOWN = "unknown"


class CostKind(StrEnum):
    PROVIDER_OBSERVED = "provider_observed"
    ESTIMATE = "estimate"
    INVOICE = "invoice"
    UNKNOWN = "unknown"


class TurnBoundary(StrEnum):
    """Which part of a session a measurement covers. Never inferred from totals."""

    FIRST_TURN = "first_turn"
    FIXED_ROUND = "fixed_round"
    WHOLE_SESSION = "whole_session"
    UNKNOWN = "unknown"


class TurnAttribution(StrictModel):
    boundary: TurnBoundary = TurnBoundary.UNKNOWN
    turn_index: int | None = Field(
        default=None,
        ge=0,
        description="Zero-based turn: required for fixed_round, 0 or omitted for first_turn.",
    )

    @model_validator(mode="after")
    def _index(self) -> TurnAttribution:
        if self.boundary == TurnBoundary.FIRST_TURN:
            if self.turn_index not in (None, 0):
                raise ValueError("first_turn has turn_index 0")
        elif (self.boundary == TurnBoundary.FIXED_ROUND) != (self.turn_index is not None):
            raise ValueError("turn_index is required for fixed_round and only there")
        return self


class TokenCounts(StrictModel):
    """Token counts. Any field may be missing; do not treat missing as zero.

    ``cached`` and ``reasoning`` are recorded only when the provider reports them separately.
    They are **not** added to ``input``/``output``/``total`` here; they may already be inside
    those totals.
    """

    input: int | None = Field(default=None, ge=0)
    output: int | None = Field(default=None, ge=0)
    total: int | None = Field(default=None, ge=0)
    cached: int | None = Field(default=None, ge=0)
    reasoning: int | None = Field(default=None, ge=0)

    def missing_names(self, prefix: str = "") -> list[str]:
        out = []
        for name in ("input", "output", "total", "cached", "reasoning"):
            if getattr(self, name) is None:
                out.append(f"{prefix}{name}" if prefix else name)
        return out


class CostAmount(StrictModel):
    amount: float | None = Field(default=None, ge=0)
    currency: str | None = Field(
        default=None, description="ISO-like code, e.g. USD. None if unknown."
    )
    kind: CostKind = CostKind.UNKNOWN
    attribution_scope: str | None = Field(
        default=None,
        description="What the amount covers, e.g. 'requested_execution', 'invoice_period'.",
    )


class ModelBreakdown(StrictModel):
    model: str
    provider: str | None = None
    tokens: TokenCounts = Field(default_factory=TokenCounts)
    cost: CostAmount | None = None


class UsageQuery(StrictModel):
    """Identity a collector uses to fetch usage. All fields optional; unknown stays unset."""

    run_id: str | None = None
    task_id: str | None = None
    stage_id: str | None = None
    execution_id: str | None = None
    execution_type: str | None = Field(
        default=None, description="Provider execution kind, e.g. 'session' or 'trajectory'."
    )
    provider: str | None = None
    model: str | None = None


class UsageSnapshot(StrictModel):
    """One observation of resource use. Missing fields stay null; completeness is explicit."""

    schema_version: str = USAGE_SNAPSHOT_SCHEMA_VERSION
    snapshot_id: str | None = None
    scope: UsageScope = UsageScope.RUN
    query: UsageQuery = Field(default_factory=UsageQuery)
    provider: str | None = None
    model: str | None = None
    source: UsageSource = UsageSource.UNKNOWN
    completeness: Completeness = Completeness.UNKNOWN
    includes_children: bool | None = Field(
        default=None,
        description="True if token/cost totals include child agents; None if unknown.",
    )
    child_overlap: ChildOverlap = ChildOverlap.UNKNOWN
    turn: TurnAttribution = Field(
        default_factory=TurnAttribution,
        description="Turn boundary the usage covers; unknown unless the collector recorded it.",
    )
    collected_at: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    elapsed_seconds: float | None = Field(default=None, ge=0)
    tokens: TokenCounts = Field(default_factory=TokenCounts)
    child_tokens: TokenCounts | None = Field(
        default=None,
        description="Child/subagent tokens stored separately; never silently added to tokens.",
    )
    cost: CostAmount | None = None
    child_cost: CostAmount | None = None
    by_model: list[ModelBreakdown] = Field(default_factory=list)
    missing_fields: list[str] = Field(
        default_factory=list,
        description="Names of fields that were unavailable at collection time.",
    )
    notes: str = ""
    extra: dict[str, JsonValue] = Field(
        default_factory=dict,
        description="Provider-specific leftover fields; not interpreted by core metrics.",
    )

    @model_validator(mode="after")
    def _version(self) -> UsageSnapshot:
        if self.schema_version != USAGE_SNAPSHOT_SCHEMA_VERSION:
            raise ValueError(
                f"unsupported usage schema {self.schema_version!r}; "
                f"expected {USAGE_SNAPSHOT_SCHEMA_VERSION}"
            )
        return self

    def recorded_missing(self) -> list[str]:
        """Fields that are actually None, plus any collector-declared gaps."""
        names = list(self.missing_fields)
        names.extend(self.tokens.missing_names("tokens."))
        if self.elapsed_seconds is None:
            names.append("elapsed_seconds")
        if self.cost is None or self.cost.amount is None:
            names.append("cost.amount")
        if self.provider is None:
            names.append("provider")
        # de-dupe, stable order
        seen: set[str] = set()
        out: list[str] = []
        for n in names:
            if n not in seen:
                seen.add(n)
                out.append(n)
        return out


class EventPresence(StrEnum):
    """Whether a late read established that usage events exist for the execution."""

    CONFIRMED_PRESENT = "confirmed_present"
    CONFIRMED_ABSENT = "confirmed_absent"
    UNVERIFIED = "unverified"


class UsageSupplement(StrictModel):
    """A separate late read for one execution, kept beside the original snapshot."""

    schema_version: str = USAGE_SUPPLEMENT_SCHEMA_VERSION
    execution_id: str
    source: Literal["replica"] = "replica"
    read_at: str
    query_scope: UsageQuery
    presence: EventPresence = EventPresence.UNVERIFIED
    absence_evidence: str | None = Field(
        default=None, description="Required for confirmed_absent: why zero events is final."
    )
    snapshot: UsageSnapshot | None = Field(
        default=None, description="Present exactly when presence is confirmed_present."
    )

    @model_validator(mode="after")
    def _consistent(self) -> UsageSupplement:
        if self.schema_version != USAGE_SUPPLEMENT_SCHEMA_VERSION:
            raise ValueError(f"unsupported usage supplement schema {self.schema_version!r}")
        if self.query_scope.execution_id != self.execution_id:
            raise ValueError("query_scope.execution_id must equal execution_id")
        present = self.presence == EventPresence.CONFIRMED_PRESENT
        if present != (self.snapshot is not None):
            raise ValueError("snapshot is required for confirmed_present and only there")
        if self.snapshot is not None and self.snapshot.query.execution_id != self.execution_id:
            raise ValueError("snapshot.query.execution_id must equal execution_id")
        if (self.presence == EventPresence.CONFIRMED_ABSENT) != bool(self.absence_evidence):
            raise ValueError("absence_evidence is required for confirmed_absent and only there")
        return self


class ExecutionUsageStatus(StrEnum):
    """One execution's usage after reconciliation. Only reported is summed."""

    REPORTED = "reported"
    ZERO_REPORTED = "zero_reported"
    CONFIRMED_ABSENT = "confirmed_absent"
    UNRESOLVED = "unresolved"
    MISSING = "missing"


class ReconciledExecution(StrictModel):
    execution_id: str
    status: ExecutionUsageStatus
    origin: Literal["receipt", "supplement"] | None = None
    turn: TurnAttribution = Field(default_factory=TurnAttribution)
    snapshot: UsageSnapshot | None = None
