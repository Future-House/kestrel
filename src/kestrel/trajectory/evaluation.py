"""Post-session judgments over a named, versioned and bounded evaluation input."""

from collections.abc import Sequence
from typing import Literal, Protocol

from pydantic import Field, FiniteFloat, StrictBool

from kestrel.models.common import StrictModel
from kestrel.models.evidence import Digest, Text
from kestrel.models.usage import CostAmount, TokenCounts
from kestrel.trajectory.atif import EvidenceLocation, Projection, Question


class Judgment(StrictModel):
    question: Question
    status: Literal["answered", "abstained", "unavailable", "invalid_response"]
    value: StrictBool | FiniteFloat | str | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    probabilities: dict[str, float] | None = None
    supporting: list[EvidenceLocation] = Field(default_factory=list)
    contradictory: list[EvidenceLocation] = Field(default_factory=list)
    unresolved_citations: int = Field(default=0, ge=0)


class Evaluation(StrictModel):
    schema_version: Literal["kestrel.trajectory_evaluation/v1"] = "kestrel.trajectory_evaluation/v1"
    input_sha256: Digest
    request_sha256: Digest | None = None
    method: Text
    origin: Literal["model_judgment", "deterministic_check", "hybrid"]
    model: str | None = None
    provider: str | None = None
    request_id: str | None = None
    latency_seconds: float = Field(ge=0, allow_inf_nan=False)
    tokens: TokenCounts | None = None
    cost: CostAmount | None = None
    limitations: tuple[str, ...] = ()
    judgments: list[Judgment]


class Evaluator(Protocol):
    def __call__(self, projection: Projection, questions: Sequence[Question]) -> Evaluation: ...
