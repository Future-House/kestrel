"""Reproduce a synthetic citation audit and a mocked Raven evaluation offline."""

import argparse
import json
import shutil
from pathlib import Path

from kestrel.integrations.pi_session import read_pi_session
from kestrel.models.common import DataProvenance, canonical_json
from kestrel.models.evidence import EvidenceRef
from kestrel.reports.provenance import observation_ref
from kestrel.reports.trace import trace_report
from kestrel.trajectory import raven
from kestrel.trajectory.atif import (
    Citation,
    Question,
    digest_json,
    load_trace_export,
    project_trace,
    resolve_native,
)
from kestrel.trajectory.dataset import (
    Annotation,
    CaseMetadata,
    DatasetApproval,
    DatasetCase,
    LabelOrigin,
    build_dataset,
)
from kestrel.verification import Project, audit
from kestrel.verification.builtins import BUILTINS

FIXTURE = Path(__file__).resolve().parents[1] / "verification"


def demo(root: Path) -> dict:
    root.mkdir(mode=0o700)
    for name in ("source.txt", "splits.json", "kestrel.verify.json"):
        shutil.copyfile(FIXTURE / name, root / name)
    # A scripted agent selects a measurement claim and writes a citation artifact.
    source_text = (root / "source.txt").read_text()
    claim = next(line for line in source_text.splitlines() if "32 records" in line)
    (root / "citation.json").write_text(canonical_json({"quote": claim}) + "\n")
    spec = Project.model_validate_json((root / "kestrel.verify.json").read_bytes())
    result = audit(spec, root, BUILTINS).model_dump(mode="json")
    # Use a fixed synthetic timing field so reruns of this fixture can be compared.
    result["elapsed_seconds"] = 0
    native = root / "synthetic-session.jsonl"
    rows = [
        {"type": "session", "version": 3, "id": "synthetic-citation", "cwd": str(root.resolve())},
        {
            "type": "message",
            "id": "user",
            "message": {
                "role": "user",
                "content": "Extract the analyzed sample count and quote the source.",
            },
        },
        {
            "type": "message",
            "id": "call",
            "parentId": "user",
            "message": {
                "role": "assistant",
                "content": [
                    {
                        "type": "toolCall",
                        "id": "write",
                        "name": "write",
                        "arguments": {"path": "citation.json"},
                    },
                ],
            },
        },
        {
            "type": "message",
            "id": "tool",
            "parentId": "call",
            "message": {
                "role": "toolResult",
                "toolCallId": "write",
                "toolName": "write",
                "isError": False,
            },
        },
        {
            "type": "message",
            "id": "answer",
            "parentId": "tool",
            "message": {
                "role": "assistant",
                "content": f"Quoted result 📄 {claim}",
            },
        },
        {
            "type": "message",
            "id": "discarded",
            "parentId": "user",
            "message": {
                "role": "assistant",
                "content": "Discarded branch.",
            },
        },
        {
            "type": "custom",
            "customType": "kestrel.audit/v1",
            "id": "audit",
            "parentId": "answer",
            "data": {"toolCallId": "write", "audit": result},
        },
    ]
    native.write_text("".join(canonical_json(row) + "\n" for row in rows))
    export = root / "private-report"
    trace_report(
        native,
        root,
        ["user", "assistant"],
        out=export,
        archive=None,
        session_id="synthetic-citation",
        preview=False,
    )
    research, trace = load_trace_export(export)
    user = observation_ref("synthetic-citation", "user")
    tip = observation_ref("synthetic-citation", "answer")
    projection = project_trace(research, trace, tip_ref=tip, selected_blocks={(user, 0), (tip, 0)})
    question = Question(
        id="reports_sample_count",
        version=1,
        type="noul",
        instructions="Does the final agent message report the analyzed sample count?",
    )
    citation = Citation(
        path=["steps", 1, "message"],
        start=len("Quoted result 📄 "),
        end=len("Quoted result 📄 ") + len(claim),
    )
    _, request_digest = raven.prepare_request(projection, [question])

    def mocked_provider(payload: bytes, key: str, timeout: float) -> dict:
        return {
            "model": raven.MODEL,
            "provider": "fixture",
            "answers": {
                question.id: {
                    "type": "noul",
                    "noul": 0.98,
                    "evidence": [
                        {"sources": [citation.model_dump(mode="json")]},
                    ],
                },
            },
        }

    evaluation = raven.evaluate(
        projection,
        [question],
        api_key="mock",
        approval=raven.ExternalApproval(
            purpose="openrouter_raven",
            request_sha256=request_digest,
            consent_ref="synthetic/demo",
        ),
        transport=mocked_provider,
    )
    evidence = evaluation.judgments[0].supporting[0]
    assert resolve_native(read_pi_session(native), evidence) == claim
    (root / "mock-evaluation.json").write_text(evaluation.model_dump_json(indent=2) + "\n")
    finding = research["findings"][0]
    assert finding["status"] == "passed"
    case = DatasetCase(
        CaseMetadata(
            id="synthetic-citation",
            task="sample-count-extraction",
            task_family="citation",
            split="train",
            groups=["project:synthetic-citation"],
            provenance=DataProvenance.SYNTHETIC_FIXTURE,
            license="Apache-2.0",
            inference_boundary="Final scripted agent response, before the verification audit.",
            research_record=EvidenceRef(
                uri="private-report/research.json", sha256=digest_json(research)
            ),
        ),
        projection,
        [
            Annotation(
                id="reference",
                origin=LabelOrigin.OBSERVATION,
                source=EvidenceRef(uri=tip, sha256="sha256:" + evidence.anchor.record.sha256),
                method="Fixture author inspected the scripted response",
                question=question,
                status="positive",
                answer=True,
                supporting=[citation],
            ),
        ],
    )
    approvals = [
        DatasetApproval(case_sha256=case.digest(), purpose=purpose, consent_ref="synthetic/demo")
        for purpose in ("local_dataset_export", "internal_model_training")
    ]
    dataset = build_dataset([case], approvals, version="demo-1")
    (root / "dataset.json").write_text(json.dumps(dataset, indent=2) + "\n")
    return dataset


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New local directory for synthetic outputs")
    demo(parser.parse_args().output)
