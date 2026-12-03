"""Normalized evaluation artifacts: the common output format of every designer.

An ``EvaluationArtifact`` is a runnable, self-describing evaluation specification:
constructs it claims to measure, tasks, graders, data sources with pins and licenses,
the selection procedure, how it was generated, and (for recipe-built artifacts) the recipe
and review-gate record. Designers that cannot express some field leave it empty and the
metric framework reports the gap; adapters must not invent values.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import Field, JsonValue, field_validator, model_serializer, model_validator

from kestrel.models.common import (
    ARTIFACT_SCHEMA_VERSION,
    LEGACY_ARTIFACT_SCHEMA_VERSIONS,
    ConstructKind,
    DataProvenance,
    ManualIntervention,
    Split,
    StrictModel,
    stable_hash,
)


class GraderKind(StrEnum):
    EXACT_MATCH = "exact_match"
    MULTIPLE_CHOICE = "multiple_choice"
    NUMERIC_TOLERANCE = "numeric_tolerance"
    KEYWORD_RUBRIC = "keyword_rubric"
    TOOL_CALL_PREDICATE = "tool_call_predicate"
    CODE_STATIC_CHECK = "code_static_check"
    # Kinds below cannot be graded offline; Kestrel records them as ungraded rather than guessing.
    LLM_JUDGE = "llm_judge"
    HUMAN_REVIEW = "human_review"
    UNKNOWN = "unknown"


class GraderSpec(StrictModel):
    kind: GraderKind
    params: dict[str, JsonValue] = Field(default_factory=dict)
    preserves_source_semantics: bool | None = Field(
        default=None,
        description="True if this is the source benchmark's original grading; None if unknown.",
    )


class GeneratorInfo(StrictModel):
    """Required for ``generated`` provenance: which model made the items, and how."""

    model: str
    prompt_id: str
    seed: int | None = None
    notes: str = ""


class DataSource(StrictModel):
    source_id: str
    kind: str = Field(
        description="pool | hf | aviary | file | local | inline | generated | unknown"
    )
    uri: str
    revision: str | None = None
    license: str | None = None
    provenance: DataProvenance | None = None
    citation: str | None = None
    config: str | None = Field(default=None, description="Dataset config/subset (e.g. HF).")
    split: str | None = Field(default=None, description="Source split name (e.g. HF 'train').")
    content_sha256: str | None = Field(
        default=None, description="Hash of the exact rows used (recipe-built artifacts)."
    )
    generator: GeneratorInfo | None = None
    expert_reviewed: bool | None = Field(
        default=None, description="Generated items count as ground truth only once reviewed."
    )

    @model_validator(mode="after")
    def _generated_needs_generator(self) -> DataSource:
        if self.provenance == DataProvenance.GENERATED and self.generator is None:
            raise ValueError(f"source {self.source_id}: provenance 'generated' needs generator")
        return self


class Transformation(StrictModel):
    """A recorded change applied to a source item (e.g. rewrite, option shuffle)."""

    name: str
    params: dict[str, JsonValue] = Field(default_factory=dict)
    changes_grading_semantics: bool | None = None


class SourceRef(StrictModel):
    source_id: str
    original_item_id: str
    transformations: list[Transformation] = Field(default_factory=list)
    parent_item_id: str | None = Field(
        default=None,
        description="Parent base case item ID for derived counterfactual variants.",
    )
    perturbation_id: str | None = Field(
        default=None,
        description="Named counterfactual perturbation identifier.",
    )
    expected_shift: str | None = Field(
        default=None,
        description="Expected behavioral shift (e.g. invariance, abstain, flag_conflict, refuse).",
    )

    @model_serializer(mode="wrap")
    def _serialize(self, handler: Any) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        # Preserve digests of existing artifacts without counterfactual lineage.
        for key in ("parent_item_id", "perturbation_id", "expected_shift"):
            if data.get(key) is None:
                data.pop(key, None)
        return data


class EvalTask(StrictModel):
    task_id: str = Field(default="", description="Stable content-derived id; filled if empty.")
    construct_ids: list[str] = Field(default_factory=list)
    family: str = Field(default="", description="Task family, e.g. 'stat_test_selection'.")
    construct_kind: ConstructKind = ConstructKind.UNKNOWN
    prompt: str
    context: dict[str, JsonValue] = Field(default_factory=dict)
    options: list[str] | None = None
    reference: JsonValue = Field(default=None, description="Ideal answer / grading reference.")
    grader: GraderSpec
    required_tools: list[str] = Field(default_factory=list)
    source: SourceRef | None = None
    split: Split | None = None
    tags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _fill_id(self) -> EvalTask:
        if not self.task_id:
            self.task_id = compute_task_id(self)
        return self


def compute_task_id(task: EvalTask) -> str:
    """Content-derived task id: same source item + prompt + context => same id."""
    src = (task.source.source_id, task.source.original_item_id) if task.source else (None, None)
    return "t-" + stable_hash(*src, task.prompt, task.context, task.options)


class Construct(StrictModel):
    id: str
    name: str
    description: str = ""
    capability_ids: list[str] = Field(
        default_factory=list, description="Request capabilities this construct operationalizes."
    )
    construct_kind: ConstructKind = ConstructKind.UNKNOWN


class SelectionProcedure(StrictModel):
    method: str
    seed: int | None = None
    params: dict[str, JsonValue] = Field(default_factory=dict)
    excluded: list[dict[str, JsonValue]] = Field(
        default_factory=list, description="Items considered and excluded, with reasons."
    )


class GenerationRecord(StrictModel):
    """How the artifact was produced. LLM-backed designers must fill models/prompts/sampling."""

    designer: str
    designer_version: str
    models: list[str] = Field(default_factory=list)
    prompt_ids: list[str] = Field(default_factory=list)
    sampling: dict[str, JsonValue] = Field(default_factory=dict)
    wall_time_seconds: float | None = None
    cost_usd: float | None = None
    manual_interventions: int | None = None
    notes: str = ""


class RecipeRef(StrictModel):
    """Pointer to the replayable recipe that produced this artifact (the artifact of record)."""

    recipe_id: str
    sha256: str
    uri: str | None = None


class ReviewStatus(StrEnum):
    DRAFT = "draft"
    NEEDS_REVIEW = "needs_review"
    VERIFIED = "verified"  # all deterministic checks passed; nothing needs human review
    APPROVED = "approved"  # open review items approved by a named scientist
    REJECTED = "rejected"


class ReviewRecord(StrictModel):
    """Deterministic-verifier outcome plus scientist review-gate decisions."""

    status: ReviewStatus
    verifier_version: str
    failed_checks: list[str] = Field(default_factory=list)
    open_items: list[str] = Field(default_factory=list)
    decisions: list[ManualIntervention] = Field(default_factory=list)


def _migrate_artifact(data: Any) -> Any:
    """v1 -> v2: ``generation.baseline[_version]`` became ``generation.designer[_version]``."""
    if (
        not isinstance(data, dict)
        or data.get("schema_version") not in LEGACY_ARTIFACT_SCHEMA_VERSIONS
    ):
        return data
    data = dict(data)
    gen = dict(data.get("generation") or {})
    for old, new in (("baseline", "designer"), ("baseline_version", "designer_version")):
        if old in gen:
            gen[new] = gen.pop(old)
    data["generation"] = gen
    data["schema_version"] = ARTIFACT_SCHEMA_VERSION
    return data


class EvaluationArtifact(StrictModel):
    schema_version: str = ARTIFACT_SCHEMA_VERSION
    artifact_id: str = ""
    case_id: str
    title: str = ""
    constructs: list[Construct] = Field(default_factory=list)
    tasks: list[EvalTask] = Field(default_factory=list)
    sources: list[DataSource] = Field(default_factory=list)
    selection: SelectionProcedure | None = None
    generation: GenerationRecord
    known_gaps: list[str] = Field(
        default_factory=list, description="Gaps/validity issues the producer itself reports."
    )
    recipe: RecipeRef | None = None
    review: ReviewRecord | None = None
    extra: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _migrate(cls, data: Any) -> Any:
        return _migrate_artifact(data)

    @field_validator("schema_version")
    @classmethod
    def _check_version(cls, v: str) -> str:
        if v != ARTIFACT_SCHEMA_VERSION:
            raise ValueError(f"Unsupported artifact schema {v!r}")
        return v

    @model_validator(mode="after")
    def _fill_id(self) -> EvaluationArtifact:
        if not self.artifact_id:
            self.artifact_id = "a-" + stable_hash(
                self.case_id, self.generation.designer, sorted(t.task_id for t in self.tasks)
            )
        return self

    def source_by_id(self) -> dict[str, DataSource]:
        return {s.source_id: s for s in self.sources}
