"""Artifact-based scientific verification, independent of execution frameworks."""

from __future__ import annotations

import hashlib
import io
import os
import stat
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
from typing import Annotated, BinaryIO, Literal

from pydantic import Field, FiniteFloat, model_validator

from kestrel.models.common import StrictModel
from kestrel.models.scoped_evidence import ScopedHandoff

Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
_MAX_EVIDENCE_BYTES = 1_048_576
_MAX_STREAM_FILE_BYTES = 256 * _MAX_EVIDENCE_BYTES
_MAX_STREAM_AUDIT_BYTES = 512 * _MAX_EVIDENCE_BYTES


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


@dataclass(frozen=True)
class StreamingVerifier:
    """An opt-in verifier that reads from independently opened, read-only snapshots."""

    method: Method
    roles: tuple[str, ...]
    limitation: str
    check: Callable[[Mapping[str, BinaryIO]], Result]


VerifierSpec = Verifier | StreamingVerifier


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


def _evidence_path(root: Path, name: str) -> Path:
    path = Path(name)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError("evidence paths must be relative to the project, without '..'")
    path = (root / path).resolve()
    if not path.is_relative_to(root):
        raise ValueError("evidence resolves outside the project")
    return path


def _capture(root: Path, name: str) -> tuple[Evidence, bytes]:
    try:
        path = _evidence_path(root, name)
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


@dataclass(frozen=True)
class _Snapshot:
    evidence: Evidence
    path: Path | None = None
    size: int = 0


def _capture_snapshot(root: Path, name: str, target: Path, budget: int) -> _Snapshot:
    digest = hashlib.sha256()
    size = 0
    try:
        original = _evidence_path(root, name)
        flags = (
            os.O_RDONLY | getattr(os, "O_BINARY", 0)
            | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
        )
        with os.fdopen(os.open(original, flags), "rb") as source:
            before = os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode):
                raise ValueError("evidence must be a regular file")
            with target.open("xb") as snapshot:
                while chunk := source.read(_MAX_EVIDENCE_BYTES):
                    size += len(chunk)
                    if size > _MAX_STREAM_FILE_BYTES:
                        raise ValueError(
                            f"streaming evidence exceeds {_MAX_STREAM_FILE_BYTES} bytes"
                        )
                    if size > budget:
                        raise ValueError("streaming evidence exceeds the remaining audit budget")
                    digest.update(chunk)
                    snapshot.write(chunk)
            after = os.fstat(source.fileno())
            if (
                size != before.st_size
                or before.st_mtime_ns != after.st_mtime_ns
                or before.st_ctime_ns != after.st_ctime_ns
                or not os.path.samestat(after, original.stat())
            ):
                raise ValueError("evidence changed while capturing its snapshot")
    except FileNotFoundError as exc:
        if not target.exists():
            return _Snapshot(Evidence(path=name, state="missing"))
        target.unlink()
        return _Snapshot(Evidence(path=name, state="unavailable", detail=str(exc)))
    except (OSError, RuntimeError, ValueError) as exc:
        target.unlink(missing_ok=True)
        return _Snapshot(Evidence(path=name, state="unavailable", detail=str(exc)))
    return _Snapshot(Evidence(path=name, state="read", sha256=digest.hexdigest()), target, size)


def _snapshot_bytes(snapshot: _Snapshot) -> tuple[Evidence, bytes]:
    if snapshot.path is None:
        return snapshot.evidence, b""
    if snapshot.size > _MAX_EVIDENCE_BYTES:
        return Evidence(
            path=snapshot.evidence.path,
            state="unavailable",
            detail=f"evidence exceeds {_MAX_EVIDENCE_BYTES} bytes",
        ), b""
    return snapshot.evidence, snapshot.path.read_bytes()


def _run_check(
    verifier: VerifierSpec, inputs: dict[str, bytes | _Snapshot],
) -> Result:
    if isinstance(verifier, Verifier):
        byte_inputs = {role: data for role, data in inputs.items() if isinstance(data, bytes)}
        result = verifier.check(MappingProxyType(byte_inputs))
    else:
        with ExitStack() as stack:
            streams = {}
            for role, data in inputs.items():
                if isinstance(data, bytes):
                    streams[role] = stack.enter_context(io.BufferedReader(io.BytesIO(data)))
                else:
                    assert data.path is not None
                    streams[role] = stack.enter_context(data.path.open("rb"))
            result = verifier.check(MappingProxyType(streams))
    for span in result.spans or []:
        data = inputs.get(span.role)
        if data is None or span.end > (len(data) if isinstance(data, bytes) else data.size):
            raise ValueError("span outside the captured evidence")
    return result


def audit(
    project: Project,
    root: Path,
    registry: Mapping[str, VerifierSpec],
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
    relative_change = changed.relative_to(root).as_posix() if changed is not None else None
    with ExitStack() as stack:
        budget = _MAX_STREAM_AUDIT_BYTES
        directory = None
        index = 0

        def snapshot(name: str) -> _Snapshot:
            nonlocal budget, directory, index
            if directory is None:
                directory = Path(stack.enter_context(TemporaryDirectory(prefix="kestrel-audit-")))
            index += 1
            captured = _capture_snapshot(root, name, directory / str(index), budget)
            budget -= captured.size
            return captured

        return _audit(
            project, subjects, registry, lambda name: _capture(root, name),
            snapshot=snapshot, changed_path=relative_change,
        )


def _audit(
    project: Project,
    subjects: Iterable[Subject],
    registry: Mapping[str, VerifierSpec],
    capture: Callable[[str], tuple[Evidence, bytes]],
    *,
    snapshot: Callable[[str], _Snapshot] | None = None,
    changed_path: str | None = None,
) -> Audit:
    start = time.perf_counter()
    unknown = sorted({r.verifier for r in project.protocol.requirements} - registry.keys())
    if unknown:
        raise ValueError(f"unknown verifiers: {', '.join(unknown)}")
    subjects = tuple(subjects)
    stream_paths = {
        subject.evidence[role]
        for subject in subjects
        for requirement in project.protocol.requirements
        if requirement.applies_to == subject.kind
        and isinstance(verifier := registry[requirement.verifier], StreamingVerifier)
        for role in verifier.roles
        if role in subject.evidence
    } if snapshot is not None else set()
    findings = []
    captures: dict[str, tuple[Evidence, bytes]] = {}
    snapshots: dict[str, _Snapshot] = {}
    for subject in subjects:
        for req in project.protocol.requirements:
            if req.applies_to != subject.kind:
                continue
            verifier = registry[req.verifier]
            evidence: dict[str, Evidence] = {}
            inputs: dict[str, bytes | _Snapshot] = {}
            for role in verifier.roles:
                path = subject.evidence.get(role)
                if path is None:
                    evidence[role] = Evidence(path=None, state="missing")
                    continue
                if snapshot is not None and path in stream_paths:
                    if path not in snapshots:
                        snapshots[path] = snapshot(path)
                    recorded = snapshots[path]
                    if isinstance(verifier, StreamingVerifier):
                        evidence[role] = recorded.evidence
                        if recorded.evidence.state == "read":
                            inputs[role] = recorded
                        continue
                    if path not in captures:
                        captures[path] = _snapshot_bytes(recorded)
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
                    result = _run_check(verifier, inputs)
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
