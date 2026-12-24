"""Artifact-based scientific verification, independent of execution frameworks."""

from __future__ import annotations

import hashlib
import os
import stat
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import Field, FiniteFloat, model_validator

from kestrel.models.common import StrictModel
from kestrel.models.scoped_evidence import ScopedHandoff

Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
_MAX_EVIDENCE_BYTES = 1_048_576


class Status(StrEnum):
    """Original finding labels retained for saved records and existing callers."""

    PASSED = "passed"
    FAILED = "failed"
    UNVERIFIED = "unverified"
    PENDING = "pending"
    NOT_APPLICABLE = "not_applicable"
    REQUIRES_REVIEW = "requires_review"
    ERROR = "error"

    @property
    def resolves_requirement(self) -> bool:
        """A required check is settled by a pass or a supported inapplicability finding."""
        return self in (Status.PASSED, Status.NOT_APPLICABLE)


class Verdict(StrEnum):
    MEETS = "meets"
    VIOLATES = "violates"
    INAPPLICABLE = "inapplicable"
    UNDETERMINED = "undetermined"


class AssessmentState(StrEnum):
    DETERMINED = "determined"
    MISSING_EVIDENCE = "missing_evidence"
    INCONCLUSIVE = "inconclusive"
    OUTSTANDING = "outstanding"
    HUMAN_REVIEW = "human_review"
    TECHNICAL_ERROR = "technical_error"
    UNSPECIFIED = "unspecified"


class Outcome(StrictModel):
    verdict: Verdict
    assessment: AssessmentState


def _project_status(status: Status, unverified: AssessmentState) -> Outcome:
    verdict = {
        Status.PASSED: Verdict.MEETS,
        Status.FAILED: Verdict.VIOLATES,
        Status.NOT_APPLICABLE: Verdict.INAPPLICABLE,
    }.get(status, Verdict.UNDETERMINED)
    assessment = {
        Status.UNVERIFIED: unverified,
        Status.PENDING: AssessmentState.OUTSTANDING,
        Status.REQUIRES_REVIEW: AssessmentState.HUMAN_REVIEW,
        Status.ERROR: AssessmentState.TECHNICAL_ERROR,
    }.get(status, AssessmentState.DETERMINED)
    return Outcome(verdict=verdict, assessment=assessment)


class Amendment(StrictModel):
    version: Annotated[int, Field(strict=True, ge=1)]
    change: Text


class Disposition(StrictModel):
    """A recorded scientific decision on a retained protocol violation."""

    impact: Text
    rationale: Text
    decision: Literal["pending", "accepted", "rejected"]
    reviewer: Text
    decided_at: datetime
    source_run_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    amendment: Amendment | None = None


class Requirement(StrictModel):
    id: Text
    obligation: Text
    applies_to: Text
    verifier: Text
    level: Literal["required", "recommended"] = "required"


class ConfirmatoryRerun(StrictModel):
    """A material endpoint amendment and the exact task it authorizes."""

    previous_endpoint: Text
    primary_endpoint: Text
    rationale: Text
    scope: Text
    review_artifact: Text
    inputs: Annotated[list[Text], Field(min_length=1)]

    @model_validator(mode="after")
    def endpoint_changed(self) -> ConfirmatoryRerun:
        if self.previous_endpoint == self.primary_endpoint:
            raise ValueError("A primary endpoint amendment must change the endpoint.")
        return self


class AnalysisBoundary(StrictModel):
    id: Text
    scope: Text
    handoff: Literal["approval", "delivery"]
    checks: Annotated[list[Text], Field(min_length=1)]


class Protocol(StrictModel):
    id: Text
    version: Annotated[int, Field(strict=True, ge=1)]
    requirements: Annotated[list[Requirement], Field(min_length=1)]

    rerun: ConfirmatoryRerun | None = None

    analysis_boundaries: list[AnalysisBoundary] = Field(default_factory=list)

    def digest(self) -> str:
        excluded = set()
        if self.rerun is None:
            excluded.add("rerun")
        if not self.analysis_boundaries:
            excluded.add("analysis_boundaries")
        data = self.model_dump_json(exclude=excluded)
        return hashlib.sha256(data.encode()).hexdigest()

    @model_validator(mode="after")
    def unique_requirements(self) -> Protocol:
        ids = {r.id for r in self.requirements}
        if len(ids) != len(self.requirements):
            raise ValueError("requirement IDs must be unique")
        assigned = [check for boundary in self.analysis_boundaries for check in boundary.checks]
        if (
            len({b.id for b in self.analysis_boundaries}) != len(self.analysis_boundaries)
            or len(set(assigned)) != len(assigned)
            or not set(assigned) <= ids
        ):
            raise ValueError("Analysis boundaries must name unique IDs and distinct known checks.")
        if self.analysis_boundaries and self.rerun is None:
            raise ValueError("Analysis boundaries require a scoped rerun.")
        return self


class Subject(StrictModel):
    id: Text
    kind: Text
    evidence: dict[Text, Text] = Field(default_factory=dict)


class Project(StrictModel):
    schema_version: Literal["kestrel.verification_project/v1"]
    objective: Text
    protocol: Protocol
    subjects: Annotated[list[Subject], Field(min_length=1)]
    outputs: list[Text] | None = Field(
        default=None,
        description="Workspace-relative scientific deliverables declared before confirmation.",
    )

    scoped_handoff: ScopedHandoff | None = None

    @model_validator(mode="after")
    def consistent_scope(self) -> Project:
        if len({s.id for s in self.subjects}) != len(self.subjects):
            raise ValueError("subject IDs must be unique")
        if {s.kind for s in self.subjects} != {r.applies_to for r in self.protocol.requirements}:
            raise ValueError("subject kinds must match the kinds named by requirements")
        if self.scoped_handoff and self.scoped_handoff.artifact not in (self.outputs or []):
            raise ValueError("The scoped handoff must name a declared project output.")
        return self


class Evidence(StrictModel):
    path: str | None
    state: Literal["read", "missing", "unavailable"]
    sha256: str | None = None
    detail: str | None = None


class NumericComparison(StrictModel):
    name: Text
    reported: FiniteFloat
    reproduced: FiniteFloat
    absolute_tolerance: Annotated[FiniteFloat, Field(ge=0)]
    within_tolerance: bool


class Span(StrictModel):
    """Checked bytes within one evidence role, bound by that evidence's sha256."""

    role: Text
    start: Annotated[int, Field(strict=True, ge=0)]
    end: Annotated[int, Field(strict=True, ge=0)]
    line: Annotated[int, Field(strict=True, ge=1)]

    @model_validator(mode="after")
    def ordered(self) -> Span:
        if self.end < self.start:
            raise ValueError("span end must not precede its start")
        return self

    @classmethod
    def of_text(cls, role: str, text: str, index: int, length: int) -> Span:
        """Locate characters text[index:index + length] as UTF-8 byte offsets."""
        start = len(text[:index].encode())
        end = start + len(text[index : index + length].encode())
        return cls(role=role, start=start, end=end, line=text.count("\n", 0, index) + 1)


class Result(StrictModel):
    status: Status
    detail: Text
    next_action: Text | None = None
    comparisons: list[NumericComparison] | None = None
    spans: list[Span] | None = Field(
        default=None,
        description="Byte ranges of captured evidence that the verifier located, if any.",
    )
    outcome: Outcome | None = None

    @model_validator(mode="after")
    def consistent_outcome(self) -> Result:
        if self.outcome is not None:
            unresolved = (
                AssessmentState.MISSING_EVIDENCE,
                AssessmentState.INCONCLUSIVE,
                AssessmentState.UNSPECIFIED,
            )
            if not any(self.outcome == _project_status(self.status, state) for state in unresolved):
                raise ValueError("Outcome conflicts with the original finding status.")
        return self

    @classmethod
    def missing_evidence(cls, detail: str, **kwargs) -> Result:
        return cls(
            status=Status.UNVERIFIED,
            outcome=_project_status(Status.UNVERIFIED, AssessmentState.MISSING_EVIDENCE),
            detail=detail,
            **kwargs,
        )


Method = Literal["deterministic", "statistical", "model_assisted", "human_reviewed"]


@dataclass(frozen=True)
class Verifier:
    """A method with a versioned ID and named inputs supplied as captured bytes."""

    method: Method
    roles: tuple[str, ...]
    limitation: str
    check: Callable[[Mapping[str, bytes]], Result]


class Finding(Result):
    requirement: Requirement
    subject_id: str
    verifier_method: Method
    limitation: str
    evidence: dict[str, Evidence]
    disposition: Disposition | None = None

    @model_validator(mode="after")
    def project_legacy_outcome(self) -> Finding:
        if self.outcome is None:
            state = (
                AssessmentState.MISSING_EVIDENCE
                if any(e.state == "missing" for e in self.evidence.values())
                else AssessmentState.UNSPECIFIED
            )
            self.outcome = _project_status(self.status, state)
        if self.disposition is not None and self.outcome.verdict != Verdict.VIOLATES:
            raise ValueError("A scientific disposition requires a recorded protocol violation.")
        for span in self.spans or []:
            evidence = self.evidence.get(span.role)
            if evidence is None or evidence.state != "read" or evidence.sha256 is None:
                raise ValueError("A span must locate bytes in read evidence.")
        return self

    @property
    def settles_requirement(self) -> bool:
        assert self.outcome is not None
        return self.outcome.verdict in (Verdict.MEETS, Verdict.INAPPLICABLE) or (
            self.disposition is not None and self.disposition.decision == "accepted"
        )


class Audit(StrictModel):
    schema_version: Literal["kestrel.scientific_audit/v1"] = "kestrel.scientific_audit/v1"
    objective: str
    protocol_id: str
    protocol_version: int
    protocol_sha256: str
    changed_path: str | None
    findings: list[Finding]
    elapsed_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)]

    @model_validator(mode="after")
    def later_amendment_version(self) -> Audit:
        for finding in self.findings:
            disposition = finding.disposition
            if (
                disposition
                and disposition.amendment
                and disposition.amendment.version <= self.protocol_version
            ):
                raise ValueError("An amendment must identify a later protocol version.")
        return self


def _capture(root: Path, name: str) -> tuple[Evidence, bytes]:
    path = Path(name)
    try:
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("evidence paths must be relative to the project, without '..'")
        path = (root / path).resolve()
        if not path.is_relative_to(root):
            raise ValueError("evidence resolves outside the project")
    except FileNotFoundError:
        return Evidence(path=name, state="missing"), b""
    except (OSError, RuntimeError, ValueError) as exc:
        return Evidence(path=name, state="unavailable", detail=str(exc)), b""
    return _capture_file(path, name)


def _capture_file(path: Path, name: str) -> tuple[Evidence, bytes]:
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            raise ValueError("evidence must be a regular file")
        with path.open("rb") as stream:
            data = stream.read(_MAX_EVIDENCE_BYTES + 1)
        if len(data) > _MAX_EVIDENCE_BYTES:
            raise ValueError(f"evidence exceeds {_MAX_EVIDENCE_BYTES} bytes")
    except FileNotFoundError:
        return Evidence(path=name, state="missing"), b""
    except (OSError, RuntimeError, ValueError) as exc:
        return Evidence(path=name, state="unavailable", detail=str(exc)), b""
    return Evidence(path=name, state="read", sha256=hashlib.sha256(data).hexdigest()), data


def audit(
    project: Project,
    root: Path,
    registry: Mapping[str, Verifier],
    *,
    changed_path: Path | None = None,
) -> Audit:
    """Check matching subjects in order, reading each named evidence file once per audit.

    A changed path selects subjects that directly declare that file; sibling evidence for
    each selected subject is still read. A full audit does not require change observations.
    """
    root = root.resolve()
    changed = Path(os.path.abspath(root / changed_path)) if changed_path is not None else None
    if changed is not None and not changed.is_relative_to(root):
        raise ValueError("changed path must be inside the project")
    subjects = (
        subject
        for subject in project.subjects
        if changed is None
        or any(Path(os.path.abspath(root / path)) == changed for path in subject.evidence.values())
    )
    return _audit(
        project,
        subjects,
        registry,
        lambda name: _capture(root, name),
        changed_path=changed.relative_to(root).as_posix() if changed is not None else None,
    )


def _audit(
    project: Project,
    subjects: Iterable[Subject],
    registry: Mapping[str, Verifier],
    capture: Callable[[str], tuple[Evidence, bytes]],
    *,
    changed_path: str | None = None,
) -> Audit:
    start = time.perf_counter()
    unknown = sorted({r.verifier for r in project.protocol.requirements} - registry.keys())
    if unknown:
        raise ValueError(f"unknown verifiers: {', '.join(unknown)}")
    findings = []
    captures: dict[str, tuple[Evidence, bytes]] = {}
    for subject in subjects:
        for req in project.protocol.requirements:
            if req.applies_to != subject.kind:
                continue
            verifier = registry[req.verifier]
            evidence: dict[str, Evidence] = {}
            inputs: dict[str, bytes] = {}
            for role in verifier.roles:
                path = subject.evidence.get(role)
                if path is None:
                    evidence[role] = Evidence(path=None, state="missing")
                    continue
                if path not in captures:
                    captures[path] = capture(path)
                evidence[role], data = captures[path]
                if evidence[role].state == "read":
                    inputs[role] = data
            unavailable = [role for role, e in evidence.items() if e.state == "unavailable"]
            missing = [role for role, e in evidence.items() if e.state == "missing"]
            if unavailable:
                result = Result(
                    status=Status.ERROR, detail=f"Unavailable evidence: {', '.join(unavailable)}."
                )
            elif missing:
                result = Result.missing_evidence(f"Missing evidence: {', '.join(missing)}.")
            else:
                try:
                    result = verifier.check(MappingProxyType(inputs))
                    for span in result.spans or []:
                        if span.role not in inputs or span.end > len(inputs[span.role]):
                            raise ValueError("span outside the captured evidence")
                    if verifier.method == "model_assisted" and result.status in (
                        Status.PASSED,
                        Status.FAILED,
                    ):
                        result = Result(
                            status=Status.ERROR,
                            detail="Model-assisted findings must not assert pass or fail.",
                        )
                except Exception as exc:
                    result = Result(
                        status=Status.ERROR,
                        detail=f"Verifier could not assess evidence ({type(exc).__name__}).",
                    )
            findings.append(
                Finding(
                    **result.model_dump(exclude={"outcome"}),
                    outcome=result.outcome
                    or _project_status(result.status, AssessmentState.INCONCLUSIVE),
                    requirement=req,
                    subject_id=subject.id,
                    verifier_method=verifier.method,
                    limitation=verifier.limitation,
                    evidence=evidence,
                )
            )
    return Audit(
        objective=project.objective,
        protocol_id=project.protocol.id,
        protocol_version=project.protocol.version,
        protocol_sha256=project.protocol.digest(),
        changed_path=changed_path,
        findings=findings,
        elapsed_seconds=time.perf_counter() - start,
    )
