"""Provider-neutral resource measurements for an agent-under-test run.

This is **not** the builder's ``BuilderBudget`` / ``BudgetMeter`` (those meter the evaluation
designer). Unknown counts are ``None``, never coerced to zero. Nested models reject extra
fields. Schema: ``kestrel.usage_snapshot/v1``.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, JsonValue, model_validator

from kestrel.models.common import StrictModel

USAGE_SNAPSHOT_SCHEMA_VERSION = "kestrel.usage_snapshot/v1"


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
