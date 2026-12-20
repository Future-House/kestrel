"""Apply Kestrel submission policy to a version-bound Magpie assessment."""

import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from kestrel.models.common import StrictModel, canonical_json
from kestrel.models.evidence import Digest, Text
from kestrel.models.scoped_evidence import (
    AssessmentRequest,
    ScopedAssessment,
    ScopedHandoff,
    ScopedProposal,
    SourceAssertion,
)
from kestrel.verification import (
    Audit,
    Evidence,
    Project,
    Requirement,
    Result,
    Span,
    Status,
    Subject,
    Verifier,
    _audit,
    _capture,
)


def fingerprint(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def request_digest(request: AssessmentRequest) -> str:
    return fingerprint(canonical_json(request.model_dump(mode="json")).encode())


class ScopedDecision(StrictModel):
    schema_version: Literal["kestrel.scoped_decision/v1"] = "kestrel.scoped_decision/v1"
    disposition: Literal["accepted", "review_required", "failed"]
    reason: Text
    artifact_sha256: Digest
    request: AssessmentRequest | None = None
    assessment: ScopedAssessment | None = None
    audit: Audit | None = None


def _check_anchor(inputs: Mapping[str, bytes]) -> Result:
    item = SourceAssertion.model_validate_json(inputs["assertion"])
    source = inputs["source"]
    if fingerprint(source) != item.source.sha256:
        return Result(status=Status.FAILED, detail="Source bytes differ from the pinned version.")
    end = item.start + len(item.quote.encode())
    if source[item.start : end] != item.quote.encode():
        return Result(
            status=Status.FAILED, detail="Quotation does not match the pinned byte range."
        )
    return Result(
        status=Status.PASSED,
        detail="Source version and quotation byte range match.",
        spans=[
            Span(
                role="source",
                start=item.start,
                end=end,
                line=source.count(b"\n", 0, item.start) + 1,
            )
        ],
    )


ANCHOR = Verifier(
    "deterministic",
    ("source", "assertion"),
    "Checks exact bytes and quotation offsets for authored evidence assertions.",
    _check_anchor,
)


def _source_audit(config: ScopedHandoff, root: Path) -> Audit | None:
    if not config.evidence:
        return None
    verifier = "scoped_source_anchor/v1"
    captures = {}
    subjects = []
    for index, item in enumerate(config.evidence):
        key = f"assertion:{index}"
        raw = item.model_dump_json().encode()
        captures[key] = Evidence(path=None, state="read", sha256=fingerprint(raw)[7:]), raw
        subjects.append(
            Subject(
                id=item.id,
                kind="assertion",
                evidence={"source": "./" + item.source.uri, "assertion": key},
            )
        )
    project = Project(
        schema_version="kestrel.verification_project/v1",
        objective="Verify the evidence snapshot selected for submission.",
        protocol={
            "id": "scoped-submission-source-audit",
            "version": 1,
            "requirements": [
                Requirement(
                    id="source-anchor",
                    obligation="Source bytes and anchored quotation must match.",
                    applies_to="assertion",
                    verifier=verifier,
                )
            ],
        },
        subjects=subjects,
    )

    # Separate assertion keys from real source paths, even when a file is named assertion:0.
    def capture(name: str):
        if name.startswith("./"):
            return _capture(root, name[2:])
        return captures[name]

    return _audit(project, subjects, {verifier: ANCHOR}, capture)


def validate_assessment(request: AssessmentRequest, assessment: ScopedAssessment) -> None:
    if assessment.request_sha256 != request_digest(request):
        raise ValueError("Magpie result belongs to a different assessment request.")
    evidence = {item.id for item in request.evidence}
    groups = [*assessment.supporting_groups.values(), *assessment.conflicting_groups.values()]
    reported = [*assessment.excluded, *(item for group in groups for item in group)]
    if set(reported) != evidence or len(reported) != len(evidence) or any(not g for g in groups):
        raise ValueError("Magpie did not account for the audited evidence snapshot.")
    expected_status = (
        "conflict"
        if assessment.conflicting_groups
        else "supported"
        if assessment.supporting_groups
        else "insufficient"
    )
    if assessment.status != expected_status:
        raise ValueError("Magpie assessment status and attributed evidence disagree.")


def decide(
    config: ScopedHandoff,
    root: Path,
    artifact: bytes,
    project_sha256: str,
    *,
    prerequisite_failure: str | None,
) -> ScopedDecision:
    digest = fingerprint(artifact)
    record = ScopedDecision(
        disposition="failed",
        artifact_sha256=digest,
        reason=prerequisite_failure or "Delivered proposal does not satisfy its approved scope.",
    )
    if prerequisite_failure:
        return record
    try:
        proposal = ScopedProposal.model_validate_json(artifact)
    except ValueError:
        return record.model_copy(update={"reason": "Delivered proposal has an invalid structure."})
    if proposal.claim != config.claim:
        return record

    request = AssessmentRequest(
        artifact_sha256=digest,
        project_sha256="sha256:" + project_sha256,
        proposal=proposal,
        settings=config.settings,
        evidence=config.evidence,
    )
    record.request = request
    record.audit = _source_audit(config, root.resolve())
    if record.audit and any(item.status != Status.PASSED for item in record.audit.findings):
        record.disposition = "review_required"
        record.reason = "One or more source versions or quotation anchors could not be verified."
        return record

    from kestrel.integrations.magpie import assess

    try:
        assessment = ScopedAssessment.model_validate(assess(request))
        validate_assessment(request, assessment)
    except (ImportError, OSError) as exc:
        record.reason = f"Magpie assessment unavailable ({type(exc).__name__})."
        return record
    except ValueError as exc:
        record.reason = str(exc)
        return record
    except Exception as exc:
        record.reason = f"Magpie assessment failed ({type(exc).__name__})."
        return record

    record.assessment = assessment
    record.reason = assessment.reason
    record.disposition = "accepted" if assessment.status == "supported" else "review_required"
    return record
