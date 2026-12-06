"""Join a Python stage's supplied handoff to saved checks and a selected human review."""

from pathlib import Path

from kestrel.api.files import sha256_bytes
from kestrel.api.store import RunStore
from kestrel.pipelines.package import PipelineError
from kestrel.pipelines.stage_runner import STAGE_RUN_SCHEMA_VERSION, StageRunRecord
from kestrel.reviews.service import Reviews
from kestrel.stages.promote import sha256_file
from kestrel.verification import Audit


def _version(expected: str, observed: str | None) -> str:
    if observed is None:
        return "unavailable"
    return "matching" if observed == expected else "different_version"


def _file_version(path: str, expected: str) -> str:
    try:
        digest = sha256_file(Path(path))
    except OSError:
        digest = None
    return _version(expected, digest)


def _audit(path: Path | None, artifact: Path, digest: str) -> dict:
    if path is None:
        return {"status": "unavailable", "reason": "no audit selected"}
    try:
        raw = path.read_bytes()
        audit = Audit.model_validate_json(raw)
    except (OSError, ValueError):
        return {"status": "unavailable", "path": str(path), "reason": "cannot load audit"}
    findings = []
    for finding in audit.findings:
        for role, evidence in finding.evidence.items():
            if (evidence.path is None or Path(evidence.path).is_absolute()
                    or path.parent / evidence.path != artifact):
                continue
            observed = f"sha256:{evidence.sha256}" if evidence.state == "read" else None
            findings.append({
                "role": role,
                "version_status": _version(digest, observed),
                **finding.model_dump(mode="json"),
            })
    return {
        "status": "reported" if findings else "unavailable",
        "path": str(path),
        "sha256": sha256_bytes(raw),
        "protocol_sha256": audit.protocol_sha256,
        "findings": findings,
    }


def _review(store: RunStore, submission_id: str | None, artifact: Path, digest: str) -> dict:
    if submission_id is None:
        return {"status": "missing", "reason": "no human submission selected"}
    reviews = Reviews(store)
    submission = reviews.submission(submission_id)
    if submission["kind"] != "human":
        raise PipelineError("select a stored human review submission")
    manifest = reviews.manifest(submission["export_id"])
    responded = set(submission.get("item_comments", {})) | {
        row["item"] for row in submission["rows"]
        if not row["errors"] and (
            row["status"] in {"scored", "missing", "not_applicable"}
            or (row["comment"] or "").strip()
        )
    }
    for alias in responded:
        item = manifest["items"][alias]
        if item["kind"] == "Stage-final output" and item["files"]:
            selected = item["files"][0]
            if store.root / selected["source"] == artifact and selected["sha256"] is not None:
                return {
                    "status": _version(digest, selected["sha256"]),
                    "submission_id": submission_id,
                    "export_id": manifest["export_id"],
                    "rubric_version": submission["rubric_version"],
                    "item": item,
                }
    return {"status": "missing", "submission_id": submission_id,
            "reason": "submission has no response on this stage output"}


def handoff_report(
    receipt_path: Path,
    name: str,
    *,
    audit_path: Path | None = None,
    review_submission: str | None = None,
    runs_dir: Path,
) -> dict:
    """Project existing records without writing a new evidence store or inferring reads."""
    receipt_path = receipt_path.resolve()
    raw = receipt_path.read_bytes()
    run = StageRunRecord.model_validate_json(raw)
    source = run.supplied_handoffs.get(name)
    if run.schema_version != STAGE_RUN_SCHEMA_VERSION or run.stage_kind != "python" or not source:
        raise PipelineError(f"receipt does not record a supplied Python handoff named {name!r}")
    digest = run.input_checksums.get(name)
    manifest_digest = run.upstream_handoffs.get(source.producer_stage)
    if not digest or not manifest_digest:
        raise PipelineError(f"receipt lacks checksums for handoff {name!r}")
    artifact = Path(source.artifact_path)
    audit = audit_path.resolve() if audit_path is not None else None
    return {
        "schema_version": "kestrel.pipeline_handoff_report/v1",
        "consumer": {"stage_id": run.stage_id, "run_id": run.run_id, "status": run.status,
                     "receipt_path": str(receipt_path), "receipt_sha256": sha256_bytes(raw)},
        "artifact": {"name": name, "sha256": digest, **source.model_dump(),
                     "manifest_sha256": manifest_digest,
                     "manifest_status": _file_version(source.manifest_path, manifest_digest),
                     "frozen_bytes_status": _file_version(source.artifact_path, digest),
                     "supplied": "verified_copy", "confirmed_read": "not_observed"},
        "audit": _audit(audit, artifact, digest),
        "review": _review(RunStore(runs_dir), review_submission, artifact, digest),
    }
