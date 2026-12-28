"""Export frozen public development inputs and run offline comparison arms."""

import argparse
import json
import re
import subprocess
import sys
import time
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from kestrel.models.common import DataProvenance, canonical_json
from kestrel.models.evidence import EvidenceRef
from kestrel.trajectory import raven
from kestrel.trajectory.atif import Citation, Projection, Question, digest_json
from kestrel.trajectory.dataset import (
    Annotation,
    CaseMetadata,
    DatasetApproval,
    DatasetCase,
    build_dataset,
)
from kestrel.trajectory.evaluation import Evaluation
from kestrel.trajectory.export import file_digest
from kestrel.verification import Project, Result, Status, Verifier, audit

ROOT = Path(__file__).resolve().parent
HARBOR_VERSION = "0.29.0"
EXPECTED = {"GSM7147955", "GSM7147958", "GSM8029693", "GSM8029694", "GSM8029695", "GSM8029696"}
WORDS = re.compile(r"[a-z0-9]+")


def write(path, value):
    path.write_text(canonical_json(value) + "\n", encoding="utf-8")


def read(path):
    return json.loads(path.read_bytes())


def check_membership(inputs):
    """Execute the staged accession and source-fidelity rule."""
    rows = json.loads(inputs["cohort"])
    records = json.loads(inputs["snapshot"])["samples"]
    by_id = {item["accession"]: item for item in records}
    selected = {item["accession"] for item in rows}
    unexpected, missing = sorted(selected - EXPECTED), sorted(EXPECTED - selected)
    if (
        unexpected
        or missing
        or len(selected) != len(rows)
        or any(row != by_id.get(row["accession"]) for row in rows)
    ):
        return Result(
            status=Status.FAILED,
            detail=f"Unexpected accessions: {unexpected}. Missing accessions: {missing}.",
        )
    return Result(
        status=Status.PASSED,
        detail="All six expected records match the source and the fixed-food cohort.",
    )


def deterministic_check(case, case_dir):
    if "artifact_steps" not in case:
        return {"status": "not_applicable"}
    steps = case["atif"]["steps"]
    positions = case["artifact_steps"]
    snapshot = json.loads(steps[positions["inventory"]]["message"])
    cohort = json.loads(steps[positions["handoff"]]["message"])["selected_rows"]
    write(case_dir / "observed-snapshot.json", snapshot)
    write(case_dir / "observed-cohort.json", cohort)
    project = Project.model_validate(
        {
            "schema_version": "kestrel.verification_project/v1",
            "objective": "Verify N2/OP50 day 6 and 14 accession membership and source fidelity.",
            "protocol": {
                "id": "geo-fixed-food",
                "version": 1,
                "requirements": [
                    {
                        "id": "membership",
                        "obligation": "Preserve exact membership and source metadata.",
                        "applies_to": "cohort",
                        "verifier": "geo_cohort/v1",
                    },
                ],
            },
            "subjects": [
                {
                    "id": "handoff",
                    "kind": "cohort",
                    "evidence": {
                        "snapshot": "observed-snapshot.json",
                        "cohort": "observed-cohort.json",
                    },
                }
            ],
        },
    )
    verifier = Verifier(
        method="deterministic",
        roles=("snapshot", "cohort"),
        check=check_membership,
        limitation="Fixed accession membership and source fidelity.",
    )
    before = time.perf_counter()
    result = audit(project, case_dir, {"geo_cohort/v1": verifier})
    elapsed = time.perf_counter() - before
    write(case_dir / "deterministic-audit.json", result.model_dump(mode="json"))
    finding = result.findings[0]
    judgment = {Status.PASSED: "supported", Status.FAILED: "contradicted"}.get(finding.status)
    return {
        "status": finding.status,
        "judgment": judgment,
        "latency_seconds": elapsed,
        "api_cost": 0,
        "evidence_steps": list(positions.values()),
    }


def lexical(case):
    before = time.perf_counter()
    query = set(WORDS.findall(case["question"]["instructions"].lower()))
    ranks = sorted(
        (len(query & set(WORDS.findall(step["message"].lower()))), -index)
        for index, step in enumerate(case["atif"]["steps"])
    )
    return {
        "status": "retrieval_only",
        "evidence_steps": [-index for overlap, index in reversed(ranks[-2:]) if overlap],
        "latency_seconds": time.perf_counter() - before,
        "api_cost": 0,
    }


def reference_coverage(indices, reference):
    required = set(reference["evidence_steps"])
    if not required:
        return None
    alternatives = set(reference.get("alternative_evidence_steps", []))
    returned = set(indices)
    coverage = len(required & returned) / len(required)
    return (
        max(coverage, len(alternatives & returned) / len(alternatives))
        if alternatives
        else coverage
    )


def raven_receipt(path, case):
    expected = Question.model_validate(case["question"])
    projection = Projection(case["atif"], {}, ())
    request_digests = {
        raven.prepare_request(projection, [expected], public_test=public_test)[1]
        for public_test in (False, True)
    }
    if path is None:
        return {"status": "not_run"}
    if not path.is_file():
        failure_path = path.with_name("failure.json")
        if not failure_path.is_file():
            return {"status": "not_run"}
        receipt = read(failure_path)
        if receipt.get("request_sha256") not in request_digests:
            raise ValueError(f"{case['id']} has a failure receipt from a different request")
        return {"status": "provider_failure", "latency_seconds": receipt["latency_seconds"]}
    result = Evaluation.model_validate(read(path))
    if (
        result.request_sha256 not in request_digests
        or result.input_sha256 != digest_json(case["atif"])
        or len(result.judgments) != 1
        or result.judgments[0].question != expected
        or result.origin != "model_judgment"
        or result.method != "openrouter/decisions"
    ):
        raise ValueError(f"{case['id']} has a receipt from different inputs or method")
    judgment = result.judgments[0]
    indices = set()
    unresolved = judgment.unresolved_citations
    for item in [*judgment.supporting, *judgment.contradictory]:
        try:
            location = projection.locate(item.citation)
        except ValueError:
            unresolved += 1
        else:
            indices.add(location.citation.path[1])
    return {
        "status": judgment.status,
        "judgment": judgment.value,
        "latency_seconds": result.latency_seconds,
        "cost": result.cost.model_dump(mode="json") if result.cost else None,
        "tokens": result.tokens.model_dump(mode="json") if result.tokens else None,
        "evidence_steps": sorted(indices),
        "unresolved_citations": unresolved,
        "citation_support": "requires_review",
    }


def materialize(out, receipts, *, validate_harbor=False):
    if validate_harbor:
        try:
            installed = version("harbor")
        except PackageNotFoundError:
            installed = None
        if installed != HARBOR_VERSION:
            raise ValueError(f"ATIF validation requires harbor=={HARBOR_VERSION}")
    original = ROOT / "originals"
    cases_path = ROOT / "cases.json"
    reference_path = ROOT / "references.json"
    reference_file = file_digest(reference_path.read_bytes())
    case_file = file_digest(cases_path.read_bytes())
    references = read(reference_path)
    entries, comparisons = [], []
    out.mkdir(mode=0o700)
    for case in read(cases_path):
        identifier = case["id"]
        reference = references[identifier]
        case_dir = out / identifier
        case_dir.mkdir()
        atif_path = case_dir / "atif.json"
        write(atif_path, case["atif"])
        if validate_harbor:
            subprocess.run(
                [sys.executable, "-m", "harbor.utils.trajectory_validator", str(atif_path)],
                check=True,
            )
        write(case_dir / "questions.json", [case["question"]])
        arms = {
            "deterministic": deterministic_check(case, case_dir),
            "lexical": lexical(case),
            "raven": raven_receipt(
                receipts / identifier / "result.json" if receipts else None, case
            ),
        }
        for arm in arms.values():
            value = arm.get("judgment")
            if value is not None:
                arm["judgment_correct"] = value == reference["judgment"]
            if "evidence_steps" in arm:
                arm["reference_step_coverage"] = reference_coverage(
                    arm["evidence_steps"], reference
                )
        comparisons.append({"id": identifier, "expected": reference["judgment"], **arms})

        verdict = reference["judgment"]
        paths = [Citation(path=["steps", i, "message"]) for i in reference["evidence_steps"]]
        annotation = Annotation(
            id="reference/v1",
            question=Question.model_validate(case["question"]),
            origin=(
                "programmatic_verification"
                if "artifact" in reference
                else "deterministic_observation"
            ),
            source=EvidenceRef(uri="references.json", sha256=reference_file),
            method=reference["method"],
            status={
                "supported": "positive",
                "contradicted": "negative",
                "insufficient": "insufficient_evidence",
            }[verdict],
            answer=verdict if verdict != "insufficient" else None,
            supporting=paths if verdict == "supported" else [],
            contradictory=paths if verdict == "contradicted" else [],
        )
        entries.append(
            DatasetCase(
                CaseMetadata(
                    id=identifier,
                    task=case["group"],
                    task_family=case["group"],
                    split=case["split"],
                    groups=[case["group"]],
                    provenance=DataProvenance.PUBLIC_DATASET,
                    research_record=EvidenceRef(uri="cases.json", sha256=case_file),
                    license="Public factual metadata and paraphrased literature evidence.",
                    inference_boundary=case["cutoff"],
                ),
                Projection(case["atif"], {}, ("Scripted replay of public sources.",)),
                [annotation],
            ),
        )
    approvals = [
        DatasetApproval(
            case_sha256=case.digest(),
            purpose="local_dataset_export",
            consent_ref="public-fixture-local-development",
        )
        for case in entries
    ]
    write(out / "dataset.json", build_dataset(entries, approvals, version="public-raven-dev/v1"))
    write(
        out / "comparison.json",
        {
            "schema_version": "kestrel.raven_public_dev/v1",
            "inputs_sha256": case_file,
            "references_sha256": reference_file,
            "originals": {p.name: file_digest(p.read_bytes()) for p in sorted(original.iterdir())},
            "runs": comparisons,
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="New directory for offline results and ATIF inputs.")
    parser.add_argument("--receipts", type=Path, help="Optional existing per-case Raven results.")
    parser.add_argument("--validate-harbor", action="store_true", help="Validate ATIF with Harbor.")
    args = parser.parse_args()
    materialize(args.out, args.receipts, validate_harbor=args.validate_harbor)
