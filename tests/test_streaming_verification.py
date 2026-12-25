import csv
import hashlib
import json

from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.verification import Project, Result, Status, StreamingVerifier, Verifier, audit
from kestrel.verification.builtins import BUILTINS
from kestrel.verification.sequence_handoff import SEQUENCE_PREFIX


def manifest(kind, evidence, *checks):
    return Project.model_validate({
        "schema_version": "kestrel.verification_project/v1",
        "objective": "Preserve a synthetic protein assay data handoff.",
        "protocol": {
            "id": "sequence-handoff", "version": 1,
            "requirements": [
                {"id": str(index), "applies_to": kind, "obligation": "Check captured evidence.",
                 "verifier": verifier}
                for index, verifier in enumerate(checks)
            ],
        },
        "subjects": [{"id": kind, "kind": kind, "evidence": evidence}],
    })


def test_large_sft_export_and_same_row_count_sequence_loss(tmp_path):
    # Synthetic records modeled on the GFP fluorescence packaging workflow.
    reference = tmp_path / "reference.csv"
    delivered = tmp_path / "delivered.jsonl"
    sequence = "ACDEFGHIKLMNPQRSTVWY" * 12
    absent_id = "fixture-4000"
    count = 5000
    with reference.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("variant_id", "sequence", "fluorescence_score"))
        for index in reversed(range(count)):
            writer.writerow((f"fixture-{index:04d}", sequence, "2.500"))

    def write_jsonl(*, blank=False):
        with delivered.open("w", encoding="utf-8") as stream:
            for index in range(count):
                key = f"fixture-{index:04d}"
                content = "" if blank and key == absent_id else sequence
                record = {"variant_id": key, "messages": [
                    {"role": "user", "content": SEQUENCE_PREFIX + content},
                    {"role": "assistant", "content": "2.500"},
                ]}
                stream.write(json.dumps(record) + "\n")

    project = manifest("dataset", {"reference": reference.name, "delivered": delivered.name},
                       "fluorescence_sft_handoff/v1")
    config = tmp_path / "kestrel.verify.json"
    config.write_text(project.model_dump_json())

    def run():
        report = CliRunner().invoke(app, [
            "audit", str(config), "--json",
        ])
        assert report.exit_code == 0, report.output
        return json.loads(report.stdout)["findings"][0]

    write_jsonl()
    assert min(reference.stat().st_size, delivered.stat().st_size) > 1_048_576
    passed = run()
    assert passed["status"] == "passed"
    delivered_digest = hashlib.sha256(delivered.read_bytes()).hexdigest()
    assert passed["evidence"]["delivered"]["sha256"] == delivered_digest

    write_jsonl(blank=True)
    failed = run()
    assert failed["status"] == "failed"
    assert absent_id in failed["detail"]
    assert failed["evidence"]["delivered"]["sha256"] != passed["evidence"]["delivered"]["sha256"]


def test_stream_snapshot_is_shared_and_byte_verifiers_remain_bounded(tmp_path):
    file = tmp_path / "training.jsonl"
    original = b"x" * 1_100_000
    file.write_bytes(original)
    (tmp_path / "identity.json").write_text(json.dumps({
        "uri": "fixture:training.jsonl",
        "sha256": "sha256:" + hashlib.sha256(original).hexdigest(),
    }))

    def mutate(inputs):
        assert not inputs["artifact"].writable()
        assert inputs["artifact"].read(1) == b"x"
        file.write_bytes(b"replaced")
        return Result(status=Status.PASSED, detail="Synthetic snapshot test.")

    registry = {
        **BUILTINS,
        "mutation/v1": StreamingVerifier("deterministic", ("artifact",), "Test.", mutate),
        "legacy/v1": Verifier("deterministic", ("artifact",), "Test.", lambda _: None),
    }
    project = manifest(
        "dataset", {"artifact": file.name, "identity": "identity.json"},
        "mutation/v1", "artifact_identity/v1", "legacy/v1",
    )
    mutated, identity, legacy = audit(project, tmp_path, registry).findings
    assert mutated.status == identity.status == Status.PASSED
    assert mutated.evidence["artifact"] == identity.evidence["artifact"]
    assert legacy.status == Status.ERROR
    assert legacy.evidence["artifact"].detail == "evidence exceeds 1048576 bytes"


def test_streaming_budget_produces_unavailable_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr("kestrel.verification._MAX_STREAM_FILE_BYTES", 8)
    monkeypatch.setattr("kestrel.verification._MAX_STREAM_AUDIT_BYTES", 10)
    for name, size in (("oversize", 9), ("first", 6), ("second", 6)):
        (tmp_path / name).write_bytes(b"x" * size)
    project = manifest("dataset", {"too_large": "oversize", "first": "first", "second": "second"},
                       "stream/v1")
    check = StreamingVerifier(
        "deterministic", ("too_large", "first", "second"), "Test.",
        lambda _: Result(status=Status.PASSED, detail="Should not run."),
    )
    (finding,) = audit(project, tmp_path, {"stream/v1": check}).findings
    assert finding.status == Status.ERROR
    assert finding.evidence["too_large"].detail == "streaming evidence exceeds 8 bytes"
    assert finding.evidence["first"].state == "read"
    assert "audit budget" in finding.evidence["second"].detail
