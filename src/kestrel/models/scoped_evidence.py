"""Typed claims and source assertions for a scoped submission check."""

from pathlib import PurePosixPath
from typing import Literal

from pydantic import Field, model_validator

from kestrel.models.common import StrictModel
from kestrel.models.evidence import Digest, EvidenceRef, Text


class ClaimScope(StrictModel):
    id: Text
    context: Text
    outcome: Text


class ScopedProposal(StrictModel):
    schema_version: Literal["kestrel.scoped_proposal/v1"] = "kestrel.scoped_proposal/v1"
    claim: ClaimScope
    value: Text


class SourceAssertion(StrictModel):
    id: Text
    source: EvidenceRef
    context: Text
    outcome: Text
    value: Text
    group: Text
    quote: str = Field(min_length=1)
    start: int = Field(ge=0, strict=True, description="UTF-8 byte offset of the quotation.")
    attributed_to: Text | None = None


class ObservationSettings(StrictModel):
    system: Text
    perturbation: Text | None = None
    control: Text | None = None


class ScopedHandoff(StrictModel):
    """Review-controlled snapshot. The submitting agent supplies only the proposal."""

    artifact: Text
    settings: ObservationSettings
    claim: ClaimScope
    evidence: list[SourceAssertion]

    @model_validator(mode="after")
    def validate_paths_and_ids(self):
        for name in (self.artifact, *(item.source.uri for item in self.evidence)):
            path = PurePosixPath(name)
            if not path.parts or path.is_absolute() or ".." in path.parts or str(path) != name:
                raise ValueError("Scoped handoff paths must be canonical workspace-relative paths.")
        ids = {item.id for item in self.evidence}
        if len(ids) != len(self.evidence):
            raise ValueError("Scoped handoff evidence IDs must be unique.")
        return self


class AssessmentRequest(StrictModel):
    schema_version: Literal["kestrel.scoped_assessment_request/v1"] = (
        "kestrel.scoped_assessment_request/v1"
    )
    artifact_sha256: Digest
    project_sha256: Digest
    proposal: ScopedProposal
    settings: ObservationSettings
    evidence: list[SourceAssertion]


class ScopedAssessment(StrictModel):
    schema_version: Literal["kestrel.scoped_assessment_result/v1"] = (
        "kestrel.scoped_assessment_result/v1"
    )
    request_sha256: Digest
    engine: Text
    snapshot_fingerprint: Text
    status: Literal["supported", "conflict", "insufficient"]
    reason: Text
    supporting_groups: dict[Text, list[Text]]
    conflicting_groups: dict[Text, list[Text]]
    excluded: list[Text]
