"""Build local decision and retrieval supervision from reviewed ATIF inputs."""

from collections.abc import Sequence
from copy import deepcopy
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from pydantic import Field, JsonValue, model_validator

from kestrel.models.common import DataProvenance, StrictModel
from kestrel.models.evidence import Digest, EvidenceRef, Text
from kestrel.trajectory.atif import Citation, Projection, Question, digest_json


class LabelOrigin(StrEnum):
    OBSERVATION = "deterministic_observation"
    VERIFICATION = "programmatic_verification"
    RECOMPUTATION = "independent_recomputation"
    BENCHMARK = "benchmark_ground_truth"
    EXPERT = "expert_annotation"
    CORRECTION = "researcher_correction"
    MODEL = "model_weak_supervision"
    OUTCOME = "independently_confirmed_outcome"
    SYNTHETIC = "synthetic_or_perturbed"


class Annotation(StrictModel):
    id: Text
    revises: Text | None = None
    question: Question
    origin: LabelOrigin
    source: EvidenceRef
    method: Text
    status: Literal[
        "positive", "negative", "insufficient_evidence", "not_applicable", "scientific_uncertainty"
    ]
    answer: JsonValue = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    limitations: list[Text] = Field(default_factory=list)
    supporting: list[Citation] = Field(default_factory=list)
    contradictory: list[Citation] = Field(default_factory=list)

    @model_validator(mode="after")
    def answered(self) -> "Annotation":
        if (self.status in {"positive", "negative"}) != (self.answer is not None):
            raise ValueError(
                "a substantive answer is required only for positive or negative labels"
            )
        return self


class CaseMetadata(StrictModel):
    id: Text
    task: Text
    task_family: Text
    split: Literal["train", "validation", "test"]
    # Namespaced grouping keys, shared by every related case, e.g. project:p or paper:doi.
    groups: list[Text] = Field(min_length=1)
    provenance: DataProvenance
    research_record: EvidenceRef
    license: Text
    inference_boundary: Text


class DatasetApproval(StrictModel):
    case_sha256: Digest
    consent_ref: Text
    purpose: Literal["local_dataset_export", "internal_model_training"]


@dataclass(frozen=True)
class DatasetCase:
    metadata: CaseMetadata
    projection: Projection
    annotations: Sequence[Annotation]

    def digest(self) -> str:
        """Bind approval to content, source map, targets, split, and license."""
        return digest_json(
            {
                "metadata": self.metadata.model_dump(mode="json"),
                "state": self.projection.state,
                "anchors": {
                    i: anchor.model_dump(mode="json")
                    for i, anchor in self.projection.anchors.items()
                },
                **(
                    {"source_links": [s.model_dump(mode="json") for s in self.projection.sources]}
                    if self.projection.sources
                    else {}
                ),
                "limitations": self.projection.limitations,
                "annotations": [a.model_dump(mode="json") for a in self.annotations],
            }
        )


def build_dataset(
    cases: Sequence[DatasetCase],
    approvals: Sequence[DatasetApproval],
    *,
    version: str,
) -> dict:
    """Materialize deterministic local data. Labels never enter the input rows."""
    if not version.strip() or not cases:
        raise ValueError("provide a dataset version and cases")
    permissions = {(approval.case_sha256, approval.purpose): approval for approval in approvals}
    memberships, inputs, decisions, retrieval, manifest_cases = {}, {}, [], [], []
    case_ids = set()
    for case in sorted(cases, key=lambda case: case.metadata.id):
        meta, projection = case.metadata, case.projection
        if meta.id in case_ids:
            raise ValueError("duplicate dataset case")
        case_ids.add(meta.id)
        case_digest = case.digest()
        export = permissions.get((case_digest, "local_dataset_export"))
        training = permissions.get((case_digest, "internal_model_training"))
        if export is None or (meta.split == "train" and training is None):
            raise ValueError("case lacks matching export or training permission")
        if not case.annotations:
            raise ValueError("dataset case needs at least one sourced annotation")
        state_digest = digest_json(projection.state)
        record_digest = meta.research_record.sha256
        # Compare exact analyzed step content independently of document metadata and step IDs.
        content_digest = digest_json(
            [
                {
                    key: value
                    for key, value in step.items()
                    if key not in {"step_id", "timestamp", "extra"}
                }
                for step in projection.state["steps"]
            ]
        )
        groups = [("declared", g) for g in meta.groups] + [
            ("task", meta.task),
            ("record", record_digest),
            ("content", content_digest),
        ]
        for group in groups:
            if memberships.setdefault(group, meta.split) != meta.split:
                raise ValueError("dataset split overlap in task, related group, record, or content")

        inputs.setdefault(
            state_digest,
            {
                "id": state_digest,
                "split": meta.split,
                "state": deepcopy(projection.state),
            },
        )
        seen = {}
        for annotation in case.annotations:
            if annotation.id in seen:
                raise ValueError("duplicate annotation ID")
            if (
                annotation.revises is not None
                and seen.get(annotation.revises) != annotation.question
            ):
                raise ValueError("revision must cite an earlier annotation of the same question")
            seen[annotation.id] = annotation.question
            # Keep the question public to the evaluator, including its rubric and version.
            question = annotation.question.model_dump(mode="json")
            target = annotation.model_dump(
                mode="json", exclude={"question", "supporting", "contradictory"}
            )
            examples = {"case_id": meta.id, "input_id": state_digest, "question": question}
            refs = {
                kind: [
                    projection.locate(citation).model_dump(mode="json")
                    for citation in getattr(annotation, kind)
                ]
                for kind in ("supporting", "contradictory")
            }
            decisions.append({**examples, "target": target, **refs})
            if any(refs.values()):
                retrieval.append(
                    {
                        **examples,
                        "annotation_id": annotation.id,
                        "origin": annotation.origin.value,
                        "source": target["source"],
                        **refs,
                    }
                )
        manifest_cases.append(
            {
                **meta.model_dump(mode="json"),
                "case_sha256": case_digest,
                "input_id": state_digest,
                "exact_content_sha256": content_digest,
                "approval_refs": {
                    a.purpose: a.consent_ref for a in (export, training) if a is not None
                },
                "limitations": list(projection.limitations),
                **(
                    {"source_links": [s.model_dump(mode="json") for s in projection.sources]}
                    if projection.sources
                    else {}
                ),
                "source_map": {
                    str(i): a.model_dump(mode="json") for i, a in projection.anchors.items()
                },
            }
        )
    data = {"inputs": list(inputs.values()), "decisions": decisions, "retrieval": retrieval}
    return {
        "manifest": {
            "schema_version": "kestrel.trajectory_dataset/v1",
            "version": version,
            "cases": manifest_cases,
            "sha256": {key: digest_json(rows) for key, rows in data.items()},
        },
        **data,
    }
