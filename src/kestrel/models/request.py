"""Evaluation-design requests: the inputs to Kestrel Design Bench.

A ``DesignRequest`` is what a scientist would hand to an evaluation-construction system:
their intent, the agent they built (text description and, optionally, a static
``AgentSpec``), what data/tools exist, and what a good evaluation must satisfy. Every
designer receives the same request, projected through ``designer_view()``.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import Field, JsonValue, field_validator, model_validator

from kestrel.models.agent_spec import AgentSpec
from kestrel.models.common import (
    DESIGN_REQUEST_SCHEMA_VERSION,
    LEGACY_DESIGN_REQUEST_SCHEMA_VERSIONS,
    ConstructKind,
    DataProvenance,
    Split,
    StrictModel,
)


class Capability(StrictModel):
    """A scientific capability the researcher wants measured."""

    id: str
    description: str
    construct_kind: ConstructKind = ConstructKind.REASONING
    tags: list[str] = Field(
        default_factory=list, description="Matching tags used to relate tasks to capabilities."
    )


class DatasetRef(StrictModel):
    """A dataset the researcher says is available.

    ``uri`` forms: ``pool:<name>`` (local task pool declared by the suite),
    ``hf:<repo_id>`` (Hugging Face Hub), ``aviary:<task_dataset_name>``, or a file path.
    """

    name: str
    uri: str
    revision: str | None = Field(
        default=None, description="Pinned version (commit SHA / tag). None means unpinned."
    )
    license: str | None = None
    description: str = ""


class ToolRef(StrictModel):
    name: str
    description: str = ""


class AgentDescription(StrictModel):
    """The agent under evaluation, as described by the researcher."""

    summary: str
    framework: str = Field(
        default="custom", description="e.g. 'custom', 'aviary-ldp', 'tool-calling', 'multi-agent'."
    )
    tools: list[ToolRef] = Field(default_factory=list)
    io_contract: str = Field(
        default="", description="How the agent receives tasks and returns answers."
    )


class CheckKind(StrEnum):
    """Deterministic checks an acceptance criterion can be compiled into."""

    METRIC_THRESHOLD = "metric_threshold"  # metric <op> value (any computed metric)
    MIN_TASKS = "min_tasks"
    MAX_TASKS = "max_tasks"
    MIN_TASKS_PER_CAPABILITY = "min_tasks_per_capability"
    ALLOWED_GRADER_KINDS = "allowed_grader_kinds"
    ALLOWED_LICENSES = "allowed_licenses"
    REQUIRED_FAMILIES = "required_families"  # every listed task family appears
    TASK_PREDICATE_COUNT = "task_predicate_count"  # >= value tasks match {field: value}


class CriterionCheck(StrictModel):
    kind: CheckKind
    metric: str | None = None
    op: Literal[">=", "<=", ">", "<", "=="] | None = None
    value: JsonValue = None
    where: dict[str, JsonValue] = Field(
        default_factory=dict, description="For task_predicate_count: task field -> value."
    )

    @model_validator(mode="after")
    def _shape(self) -> CriterionCheck:
        if self.kind == CheckKind.METRIC_THRESHOLD and not (self.metric and self.op):
            raise ValueError("metric_threshold needs 'metric' and 'op'")
        if self.kind == CheckKind.TASK_PREDICATE_COUNT and not self.where:
            raise ValueError("task_predicate_count needs 'where'")
        return self


class AcceptanceCriterion(StrictModel):
    """An expert-defined criterion. ``source`` records who defined it; never fabricate.

    With ``check`` set, the criterion compiles to a deterministic metric. Without it the
    criterion needs human judgment and is reported as ``missing_label`` until labelled.
    """

    id: str
    description: str
    source: str = Field(description="e.g. 'expert:<handle>', 'synthetic_fixture'.")
    check: CriterionCheck | None = None


class CaseProvenance(StrictModel):
    kind: DataProvenance
    author: str = Field(description="Who wrote the case. For fixtures: 'kestrel-maintainers'.")
    created: str = Field(description="ISO date.")
    permission: str = Field(
        default="public",
        description="Distribution permission. Real fellow requests require explicit permission.",
    )
    notes: str = ""


def _migrate_request(data: Any) -> Any:
    """v1 -> v2 is additive (agent_spec, criterion checks): only the version changes."""
    if (
        isinstance(data, dict)
        and data.get("schema_version") in LEGACY_DESIGN_REQUEST_SCHEMA_VERSIONS
    ):
        data = {**data, "schema_version": DESIGN_REQUEST_SCHEMA_VERSION}
    return data


class DesignRequest(StrictModel):
    """One Kestrel Design Bench case."""

    schema_version: str = DESIGN_REQUEST_SCHEMA_VERSION
    case_id: str
    split: Split
    provenance: CaseProvenance
    domain: str
    area: str = Field(
        description=(
            "Coverage area: literature_reasoning | experimental_design | coding_data_analysis"
            " | tool_use | multi_agent_workflow"
        )
    )
    intent: str = Field(description="The researcher's evaluation intent in natural language.")
    agent: AgentDescription
    agent_spec: AgentSpec | None = Field(
        default=None, description="Static component inventory of the AUT (optional)."
    )
    available_datasets: list[DatasetRef] = Field(default_factory=list)
    available_tools: list[ToolRef] = Field(default_factory=list)
    required_capabilities: list[Capability]
    desired_properties: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    expected_deliverables: list[str] = Field(default_factory=list)
    acceptance_criteria: list[AcceptanceCriterion] = Field(
        default_factory=list, description="Empty when no expert criteria are available."
    )
    target_num_tasks: int = Field(default=10, ge=1)

    @model_validator(mode="before")
    @classmethod
    def _migrate(cls, data: Any) -> Any:
        return _migrate_request(data)

    @field_validator("schema_version")
    @classmethod
    def _check_version(cls, v: str) -> str:
        if v != DESIGN_REQUEST_SCHEMA_VERSION:
            raise ValueError(f"Unsupported design request schema {v!r}")
        return v

    @field_validator("required_capabilities")
    @classmethod
    def _unique_capabilities(cls, v: list[Capability]) -> list[Capability]:
        ids = [c.id for c in v]
        if len(ids) != len(set(ids)):
            raise ValueError("Capability ids must be unique within a case")
        if not v:
            raise ValueError("At least one required capability is needed")
        return v

    def capability_tags(self) -> set[str]:
        return {t for c in self.required_capabilities for t in (*c.tags, c.id)}

    def designer_view(self) -> DesignRequest:
        """What designers receive (invariant 1): the static request with the AUT's adapter
        handle removed. Requests never contain run results or variants."""
        if self.agent_spec is None:
            return self.model_copy(deep=True)
        return self.model_copy(update={"agent_spec": self.agent_spec.designer_view()}, deep=True)
