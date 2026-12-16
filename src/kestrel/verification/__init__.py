"""Artifact-based scientific verification, independent of execution frameworks."""

from __future__ import annotations

import hashlib
import os
import stat
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import Field, model_validator

from kestrel.models.common import StrictModel

Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
_MAX_EVIDENCE_BYTES = 1_048_576


class Status(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    UNVERIFIED = "unverified"
    PENDING = "pending"
    NOT_APPLICABLE = "not_applicable"
    REQUIRES_REVIEW = "requires_review"
    ERROR = "error"


class Requirement(StrictModel):
    id: Text
    obligation: Text
    applies_to: Text
    verifier: Text
    level: Literal["required", "recommended"] = "required"


class Protocol(StrictModel):
    id: Text
    version: Annotated[int, Field(strict=True, ge=1)]
    requirements: Annotated[list[Requirement], Field(min_length=1)]

    def digest(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()

    @model_validator(mode="after")
    def unique_requirements(self) -> Protocol:
        if len({r.id for r in self.requirements}) != len(self.requirements):
            raise ValueError("requirement IDs must be unique")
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

    @model_validator(mode="after")
    def consistent_scope(self) -> Project:
        if len({s.id for s in self.subjects}) != len(self.subjects):
            raise ValueError("subject IDs must be unique")
        if {s.kind for s in self.subjects} != {r.applies_to for r in self.protocol.requirements}:
            raise ValueError("subject kinds must match the kinds named by requirements")
        return self


class Evidence(StrictModel):
    path: str | None
    state: Literal["read", "missing", "unavailable"]
    sha256: str | None = None
    detail: str | None = None


class Result(StrictModel):
    status: Status
    detail: Text
    next_action: Text | None = None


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


class Audit(StrictModel):
    schema_version: Literal["kestrel.scientific_audit/v1"] = "kestrel.scientific_audit/v1"
    objective: str
    protocol_id: str
    protocol_version: int
    protocol_sha256: str
    changed_path: str | None
    findings: list[Finding]
    elapsed_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)]


def _capture(root: Path, name: str) -> tuple[Evidence, bytes]:
    path = Path(name)
    try:
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("evidence paths must be relative to the project, without '..'")
        path = (root / path).resolve()
        if not path.is_relative_to(root):
            raise ValueError("evidence resolves outside the project")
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
    start = time.perf_counter()
    root = root.resolve()
    changed = Path(os.path.abspath(root / changed_path)) if changed_path is not None else None
    if changed is not None and not changed.is_relative_to(root):
        raise ValueError("changed path must be inside the project")
    unknown = sorted({r.verifier for r in project.protocol.requirements} - registry.keys())
    if unknown:
        raise ValueError(f"unknown verifiers: {', '.join(unknown)}")
    findings = []
    captures: dict[str, tuple[Evidence, bytes]] = {}
    for subject in project.subjects:
        if changed is not None and not any(
            Path(os.path.abspath(root / path)) == changed for path in subject.evidence.values()
        ):
            continue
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
                    captures[path] = _capture(root, path)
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
                result = Result(
                    status=Status.UNVERIFIED, detail=f"Missing evidence: {', '.join(missing)}."
                )
            else:
                try:
                    result = verifier.check(MappingProxyType(inputs))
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
                    **result.model_dump(),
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
        changed_path=changed.relative_to(root).as_posix() if changed is not None else None,
        findings=findings,
        elapsed_seconds=time.perf_counter() - start,
    )
