"""AUT-emitted labels for child executions. Schema: ``kestrel.child_span/v1``.

Kestrel does not infer DTO passes, Heron query text, or pipeline stages. An agent under
test (or its adapter) emits a span when it dispatches a child ``execution_id``. Unknown
``role`` is valid. A missing span is not a zero-cost child.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field, field_validator, model_validator

from kestrel.models.common import StrictModel

CHILD_SPAN_SCHEMA_VERSION = "kestrel.child_span/v1"
SPAN_COVERAGE_SCHEMA_VERSION = "kestrel.span_coverage/v1"

# Suggested outcome strings. AgentSpec may define others; core does not reject them.
SUGGESTED_SPAN_OUTCOMES = ("ok", "no_evidence", "error", "cancelled", "unknown")

SpanScalar = str | int | float | bool | None


class SpanVocab(StrictModel):
    """Allowed ``role`` (and optional ``outcome``) strings for one AgentSpec.

    Out-of-vocab roles are recorded as ``role=unknown`` with the original in ``attrs``,
    not a crash. Empty ``roles`` means any role string is kept as emitted.
    """

    roles: list[str] = Field(default_factory=list)
    outcomes: list[str] = Field(default_factory=list)


class ChildSpan(StrictModel):
    """One child execution label. No claim text, query text, or DTO pass columns."""

    schema_version: str = CHILD_SPAN_SCHEMA_VERSION
    execution_id: str
    parent_id: str | None = Field(
        default=None, description="Session/job id that dispatched this child, if known."
    )
    role: str = Field(
        description="Adapter-defined role, or 'unknown'. Core does not interpret DTO passes."
    )
    unit_id: str | None = Field(
        default=None,
        description="Opaque source/candidate/paper id. Not claim or query text.",
    )
    outcome: str | None = None
    t_dispatch: str | None = Field(default=None, description="ISO UTC dispatch time, if known.")
    t_done: str | None = Field(default=None, description="ISO UTC completion time, if known.")
    attrs: dict[str, SpanScalar] = Field(
        default_factory=dict,
        description="Optional scalars (pass_number, e7_round, prompt hash). Not required columns.",
    )

    @field_validator("execution_id")
    @classmethod
    def _eid(cls, v: str) -> str:
        text = str(v).strip()
        if not text:
            raise ValueError("execution_id must be non-empty")
        return text

    @field_validator("role")
    @classmethod
    def _role(cls, v: str) -> str:
        text = str(v).strip()
        if not text:
            raise ValueError("role must be non-empty")
        return text

    @field_validator("attrs")
    @classmethod
    def _scalar_attrs(cls, v: dict[str, Any]) -> dict[str, SpanScalar]:
        out: dict[str, SpanScalar] = {}
        for key, val in v.items():
            if val is not None and not isinstance(val, (str, int, float, bool)):
                raise ValueError(
                    f"attrs[{key!r}] must be a JSON scalar (str, int, float, bool, null)"
                )
            out[str(key)] = val
        return out

    @model_validator(mode="after")
    def _version(self) -> ChildSpan:
        if self.schema_version != CHILD_SPAN_SCHEMA_VERSION:
            raise ValueError(
                f"unsupported child_span schema {self.schema_version!r}; "
                f"expected {CHILD_SPAN_SCHEMA_VERSION}"
            )
        return self


class RoleRollup(StrictModel):
    role: str
    n: int = Field(ge=0)
    usd: float | None = Field(
        default=None,
        description="Sum of usage cost_usd for this role. None if any row is missing USD.",
    )


class SpanCoverageReport(StrictModel):
    """Join of unique-by-execution_id usage rows to AUT spans. USD comes from usage only."""

    schema_version: str = SPAN_COVERAGE_SCHEMA_VERSION
    n_spans: int = Field(ge=0)
    n_executions: int = Field(
        default=0,
        ge=0,
        description="Unique child execution_ids from usage (plus spanned parents).",
    )
    n_labeled: int = Field(ge=0)
    n_unlabeled: int = Field(ge=0)
    usd_labeled: float | None = None
    usd_unlabeled: float | None = None
    coverage_usd: float | None = Field(
        default=None,
        description="usd_labeled / (usd_labeled + usd_unlabeled) when both sums are known.",
    )
    by_role: list[RoleRollup] = Field(default_factory=list)
    parent_ids: list[str] = Field(default_factory=list)
    notes: str = ""

    @model_validator(mode="after")
    def _version(self) -> SpanCoverageReport:
        if self.schema_version != SPAN_COVERAGE_SCHEMA_VERSION:
            raise ValueError(
                f"unsupported span_coverage schema {self.schema_version!r}; "
                f"expected {SPAN_COVERAGE_SCHEMA_VERSION}"
            )
        return self


def apply_span_vocab(span: ChildSpan, vocab: SpanVocab | None) -> ChildSpan:
    """Coerce out-of-vocab roles to ``unknown``; keep the original in ``attrs``."""
    if vocab is None or not vocab.roles:
        return span
    allowed = {r.strip() for r in vocab.roles if r and r.strip()}
    if not allowed or span.role in allowed:
        if vocab.outcomes and span.outcome and span.outcome not in set(vocab.outcomes):
            attrs = dict(span.attrs)
            attrs.setdefault("outcome_original", span.outcome)
            return span.model_copy(update={"outcome": "unknown", "attrs": attrs})
        return span
    attrs = dict(span.attrs)
    attrs.setdefault("role_original", span.role)
    return span.model_copy(update={"role": "unknown", "attrs": attrs})


def child_span_from_mapping(
    data: ChildSpan | dict[str, Any],
    *,
    vocab: SpanVocab | None = None,
) -> ChildSpan:
    span = data if isinstance(data, ChildSpan) else ChildSpan.model_validate(data)
    return apply_span_vocab(span, vocab)
