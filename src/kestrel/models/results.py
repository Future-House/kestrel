"""Result records: agent responses, graded task results, metric results, bench runs."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, JsonValue

from kestrel.models.common import StrictModel
from kestrel.models.usage import UsageSnapshot


class ToolCallRecord(StrictModel):
    name: str
    arguments: dict[str, JsonValue] = Field(default_factory=dict)


class TaskInput(StrictModel):
    """What an agent under test receives. Never includes the reference answer or grader."""

    task_id: str
    prompt: str
    context: dict[str, JsonValue] = Field(default_factory=dict)
    options: list[str] | None = None
    family: str = ""
    available_tools: list[str] = Field(default_factory=list)


class AgentResponse(StrictModel):
    answer: str = ""
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    code: str | None = None
    citations: list[str] = Field(default_factory=list)
    metadata: dict[str, JsonValue] = Field(default_factory=dict)
    trace: dict[str, JsonValue] | None = Field(
        default=None,
        description=(
            "Optional small index (ids, lengths, paths). Not full agent_state; "
            "complete logs live on disk."
        ),
    )


class GradeStatus(StrEnum):
    GRADED = "graded"
    UNGRADED_REQUIRES_JUDGE = "ungraded_requires_judge"
    AGENT_ERROR = "agent_error"
    GRADER_ERROR = "grader_error"
    NOT_RUN = "not_run"  # skipped (e.g. budget stop requested); not a scientific grade


class TaskResult(StrictModel):
    task_id: str
    status: GradeStatus
    score: float | None = None
    passed: bool | None = None
    detail: str = ""
    response: AgentResponse | None = None
    usage: UsageSnapshot | None = None


class AgentRunStatus(StrEnum):
    COMPLETE = "complete"
    INCOMPLETE = "incomplete"
    ERROR = "error"


class AgentRunResult(StrictModel):
    agent_name: str
    agent_version: str
    artifact_id: str
    results: list[TaskResult]
    status: AgentRunStatus = AgentRunStatus.COMPLETE
    incomplete_reason: str | None = None
    usage: UsageSnapshot | None = None
    usage_events: list[UsageSnapshot] = Field(default_factory=list)

    def graded(self) -> list[TaskResult]:
        return [r for r in self.results if r.status == GradeStatus.GRADED]

    def mean_score(self) -> float | None:
        g = self.graded()
        return sum(r.score or 0.0 for r in g) / len(g) if g else None


class DesignStatus(StrEnum):
    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"
    FAILED = "failed"
    IMPORT_ONLY = "import_only"


class DesignOutcome(StrictModel):
    """Result of asking one designer to design an evaluation for one case."""

    designer: str
    case_id: str
    status: DesignStatus
    reason: str = ""
    artifact_path: str | None = None
    wall_time_seconds: float | None = None


class MetricStatus(StrEnum):
    COMPUTED = "computed"
    NOT_APPLICABLE = "not_applicable"
    MISSING_LABEL = "missing_label"
    ERROR = "error"


class MetricTier(StrEnum):
    CORE = "core"  # fixed, always reported, cannot be disabled
    REQUEST = "request"  # parameterized by the design request
    USER = "user"  # chosen by the scientist (variants, profile metrics, acceptance criteria)


class MetricResult(StrictModel):
    metric_id: str
    metric_version: str
    dimension: str
    tier: MetricTier = MetricTier.CORE
    method: str = Field(description="objective | heuristic | expert | llm_judge")
    status: MetricStatus
    value: float | None = None
    higher_is_better: bool | None = None
    detail: str = ""
    evidence: dict[str, JsonValue] = Field(default_factory=dict)


# Deprecated names (one release): "baseline" was renamed to "designer" in M1.
BaselineStatus = DesignStatus
BaselineOutcome = DesignOutcome
