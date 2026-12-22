"""Synthetic research workflow through the public provenance API; no provider calls."""

import hashlib
import json
import re
import shutil
import socket
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.integrations.pi_session import read_pi_session
from kestrel.models.evidence import EvidenceRef
from kestrel.reports.provenance import (
    ResearchNote,
    build_research_record,
    observation_ref,
    read_record_bytes,
    reproduce_research_record,
    write_research_export,
)
from kestrel.reports.trajectory import build_pi_trajectory
from kestrel.verification import (
    Audit,
    Evidence,
    Finding,
    Requirement,
    Status,
)


def line(value):
    return json.dumps(value).encode() + b"\n"


@pytest.fixture
def workflow(tmp_path):
    data = b"measurement,control\n1,0\n"
    (tmp_path / "result.csv").write_bytes(data)
    finding = Finding(
        requirement=Requirement(
            id="control",
            obligation="Report a control",
            applies_to="result",
            verifier="csv/v1",
        ),
        subject_id="private-subject",
        status=Status.REQUIRES_REVIEW,
        detail="private finding; control adequacy needs review",
        verifier_method="deterministic",
        limitation="Checks presence, not scientific adequacy",
        evidence={
            "result": Evidence(
                path="result.csv", state="read", sha256=hashlib.sha256(data).hexdigest()
            ),
            "protocol": Evidence(path="private-protocol.txt", state="missing"),
        },
    )
    audit = Audit(
        objective="private objective",
        protocol_id="private-protocol",
        protocol_version=1,
        protocol_sha256="a" * 64,
        changed_path="result.csv",
        findings=[finding],
        elapsed_seconds=0.1,
    )
    entries = [
        {"type": "session", "version": 3, "id": "private-session"},
        {
            "type": "message",
            "id": "a",
            "message": {
                "role": "assistant",
                "content": "credential=SECRET unpublished finding",
                "model": "private-model",
                "usage": {"totalTokens": 12},
            },
        },
        {
            "type": "message",
            "id": "t",
            "parentId": "a",
            "message": {
                "role": "toolResult",
                "toolName": "private-tool",
                "toolCallId": "call",
                "isError": False,
            },
        },
        {
            "type": "custom",
            "customType": "kestrel.audit/v1",
            "id": "v",
            "parentId": "t",
            "data": {"toolCallId": "call", "audit": audit.model_dump(mode="json")},
        },
    ]
    path = tmp_path / "private-session.jsonl"
    path.write_bytes(b"".join(map(line, entries)))
    return path, entries


def _report(*args):
    return CliRunner().invoke(app, ["report", *map(str, args)])


def test_astra_indexes_only_unchanged_aggregate_files(workflow, tmp_path):
    source, _ = workflow
    native, supplement = tmp_path / "native", tmp_path / "astra"
    result = _report("--out", native, source)
    assert result.exit_code == 0, result.output
    result = _report("--astra", "--out", supplement, source)
    assert result.exit_code == 0, result.output

    declaration = (supplement / "astra.yaml").read_bytes()
    analysis = yaml.safe_load(declaration)
    assert set(analysis) == {"spec_version", "label", "description", "inputs"}
    assert analysis["spec_version"] == "0.1.0"
    paths = {entry["path"] for entry in analysis["inputs"].values()}
    assert paths == {"publication.json", "summary.csv", "methods.md"}
    assert {file.name for file in supplement.iterdir()} == paths | {"astra.yaml", "manifest.json"}
    assert not (native / "astra.yaml").exists()
    for path in paths:
        assert (supplement / path).read_bytes() == (native / path).read_bytes()
    manifest = json.loads((supplement / "manifest.json").read_bytes())
    assert manifest["files"]["astra.yaml"] == hashlib.sha256(declaration).hexdigest()

    result = _report("--astra", "--out", supplement, source)
    assert result.exit_code != 0
    assert (supplement / "astra.yaml").read_bytes() == declaration


@pytest.mark.parametrize("mode", ["--private", "--preview"])
def test_astra_rejects_private_and_trace_modes(workflow, tmp_path, mode):
    source, _ = workflow
    dest = tmp_path / "rejected"
    result = _report("--astra", mode, "--out", dest, source)
    assert result.exit_code != 0
    message = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    assert "--astra requires" in message
    assert "aggregate report" in message
    assert not dest.exists()


def test_trace_is_opt_in_and_linked(workflow, tmp_path, monkeypatch):
    def reject_network(*args, **kwargs):
        pytest.fail("local report tried to open a network connection")

    monkeypatch.setattr(socket.socket, "connect", reject_network)
    source, entries = workflow
    entries[0]["cwd"] = str(tmp_path.resolve())
    entries[1]["message"]["content"] = [
        {"type": "thinking", "thinking": "excluded-reasoning"},
        {"type": "image", "data": "excluded-image"},
        {
            "type": "toolCall",
            "id": "call",
            "name": "inspect",
            "arguments": {"token": "excluded-arg"},
        },
        {"type": "text", "text": "observed answer"},
    ]
    entries[2]["message"]["content"] = "excluded-result"
    entries += [
        {
            "type": "message",
            "id": "branch",
            "parentId": "a",
            "message": {
                "role": "user",
                "content": "excluded-user",
            },
        },
        entries[1],
        {
            "type": "message",
            "id": "missing",
            "parentId": "branch",
            "message": {"role": "assistant"},
        },
    ]
    source.write_bytes(b"".join(map(line, entries)))
    default = tmp_path / "default"
    assert _report(source, "--private", "--out", default).exit_code == 0
    assert not (default / "trace.json").exists()
    assert "observed answer" not in (default / "research.json").read_text()

    opts = ("--trace-role", "assistant", "--trace-project", tmp_path)
    out = tmp_path / "authorized"
    assert _report(source, *opts, "--out", out).exit_code != 0
    preview = _report(source, *opts, "--private", "--preview", "--out", out)
    assert preview.exit_code == 0, preview.output
    assert json.loads(preview.stdout)["selected_messages"] == 2
    assert "observed answer" not in preview.stdout and not out.exists()

    result = _report(source, *opts, "--private", "--out", out)
    assert result.exit_code == 0, result.output
    record = json.loads((out / "research.json").read_bytes())
    trace_bytes = (out / "trace.json").read_bytes()
    assert b"excluded-" not in trace_bytes
    trace = json.loads(trace_bytes)
    answer, missing = trace["events"]
    a, t, v, branch, _ = record["observations"]
    assert answer == {
        "observation_ref": a["ref"],
        "record": a["record"],
        "role": "assistant",
        "text_blocks": [{"index": 3, "text": "observed answer"}],
        "tool_calls": [{"index": 2, "id": t["tool_call_id"], "name": "inspect"}],
    }
    assert answer["record"]["sha256"] == hashlib.sha256(line(entries[1])).hexdigest()
    assert missing["text_blocks"] is None
    assert branch["parent_id"] == a["id"]
    assert v["tool_result_id"] == t["id"]
    assert record["findings"][0]["observation_ref"] == v["ref"]
    manifest = json.loads((out / "manifest.json").read_bytes())
    assert manifest["files"]["trace.json"] == hashlib.sha256(trace_bytes).hexdigest()


@pytest.mark.parametrize(
    "header_change,expected",
    [
        ({"cwd": "/other-project"}, "authorized project"),
        ({"parentSession": "parent.jsonl"}, "forked sessions"),
    ],
)
def test_trace_rejects_unproven_project_scope(workflow, tmp_path, header_change, expected):
    source, entries = workflow
    entries[0].update({"cwd": str(tmp_path.resolve()), **header_change})
    source.write_bytes(b"".join(map(line, entries)))
    out = tmp_path / "out"
    opts = ("--private", "--trace-project", tmp_path, "--trace-role", "user", "--out", out)
    assert _report(*opts).exit_code != 0
    result = _report(source, *opts)
    assert result.exit_code != 0 and expected in result.output and not out.exists()
    assert "SECRET" not in result.output


def test_trace_archive_checkpoint_retry_and_integrity(workflow, tmp_path, monkeypatch):
    source, entries = workflow
    entries[0]["cwd"] = str(tmp_path.resolve())
    initial = b"".join(map(line, entries))
    later = line(
        {
            "type": "message",
            "id": "next",
            "parentId": "a",
            "message": {
                "role": "user",
                "content": "recorded correction",
            },
        }
    )
    source.write_bytes(initial + later[:-1])
    archive = tmp_path / "archive"
    archive.mkdir(mode=0o700)
    opts = (
        source,
        "--private",
        "--trace-project",
        tmp_path,
        "--trace-role",
        "user",
        "--archive",
        archive,
    )
    assert _report(*opts).exit_code != 0
    assert _report(*opts, "--trace-session-id", "wrong").exit_code != 0
    opts += ("--trace-session-id", "private-session")

    def export(*extra):
        result = _report(*opts, *extra)
        assert result.exit_code == 0, result.output
        return json.loads(result.stdout)

    assert not list(archive.iterdir())
    first = export()
    assert first["ignored_partial_tail"] and first["selected_messages"] == 0
    assert export()["status"] == "unchanged"
    source.write_bytes(initial + later[:-2] + b"\n")
    assert "invalid JSON" in _report(*opts).output
    assert len(list(archive.iterdir())) == 1
    source.write_bytes(initial + later)
    planned = export("--preview")
    second = Path(planned["destination"])
    assert not second.exists()

    write_text = Path.write_text
    with monkeypatch.context() as patch:

        def fail_trace(path, *args, **kwargs):
            if path.name == "trace.json":
                raise OSError("synthetic disk failure")
            return write_text(path, *args, **kwargs)

        patch.setattr(Path, "write_text", fail_trace)
        assert "synthetic disk failure" in _report(*opts).output
    assert len(list(archive.iterdir())) == 1
    assert export()["status"] == "exported"
    assert export()["status"] == "unchanged"
    copy = tmp_path / "copy.jsonl"
    shutil.copyfile(source, copy)
    same = _report(copy, *opts[1:])
    assert same.exit_code == 0 and json.loads(same.stdout)["status"] == "unchanged"
    assert len(list(archive.iterdir())) == 2
    (second / "trace.json").write_text("modified")
    assert "failed integrity check" in _report(*opts).output


def test_trace_stops_at_source_budget(workflow, tmp_path):
    source, entries = workflow
    entries[0]["cwd"] = str(tmp_path.resolve())
    source.write_bytes(line(entries[0]) + b" " * (8 * 1024 * 1024))
    out = tmp_path / "out"
    result = _report(
        source, "--private", "--trace-role", "user", "--trace-project", tmp_path, "--out", out
    )
    assert result.exit_code != 0 and "exceeds 8 MiB" in result.output and not out.exists()


def test_stable_refs_exact_bytes_and_changed_source(workflow, tmp_path):
    path, entries = workflow
    session = read_pi_session(path)
    ref = observation_ref(session.session_id, "a")
    assert read_record_bytes(session, ref) == line(entries[1])
    with path.open("ab") as stream:
        stream.write(line({"type": "message", "id": "b", "message": {"role": "user"}}))
    assert read_record_bytes(session, ref) == line(entries[1])
    moved = tmp_path / "moved.jsonl"
    path.rename(moved)
    assert observation_ref(read_pi_session(moved).session_id, "a") == ref
    with pytest.raises(FileNotFoundError):
        read_record_bytes(session, ref)
    moved.write_bytes(line(entries[0]) + line({**entries[1], "message": {"role": "user"}}))
    with pytest.raises(ValueError, match="changed"):
        read_record_bytes(replace(session, source_path=str(moved)), ref)
    with pytest.raises(ValueError, match="unknown"):
        read_record_bytes(session, "other")


def test_reconstruct_history_and_trace_statistics(workflow):
    path, _ = workflow
    session = read_pi_session(path)
    ref = observation_ref(session.session_id, "v")
    notes = [
        ResearchNote(id="h1", kind="hypothesis", origin="human_annotation", text="Test control"),
        ResearchNote(
            id="h2",
            kind="negative_result",
            origin="agent_reported",
            text="No supported effect",
            revises="h1",
            observation_refs=[ref],
        ),
    ]
    record = build_research_record([session], notes=notes)
    assert record == build_research_record([read_pi_session(path)], notes=notes)
    (finding,) = record["findings"]
    assert finding["observation_ref"] == ref
    assert finding["protocol"] == {"id": "private-protocol", "version": 1, "sha256": "a" * 64}
    assert finding["evidence"]["protocol"]["state"] == "missing"
    assert record["notes"][1]["origin"] == "agent_reported"
    (summary,) = record["summaries"]
    expected = build_pi_trajectory(session).publication.summary.model_dump(mode="json")
    assert summary["summary"] == expected
    assert summary["summary"]["tool_results"] == sum(
        obs["kind"] == "tool_result"
        for obs in record["observations"]
        if obs["ref"] in summary["observation_refs"]
    )
    assert summary["summary"]["finding_counts"] == {"requires_review": 1}
    assert summary["summary"]["provider_reported_usd_subtotal"] is None


def test_cross_session_identity_duplicates_and_conflicts(workflow, tmp_path):
    path, entries = workflow
    first = read_pi_session(path)
    assert build_research_record([first, first]) == build_research_record([first])
    other = tmp_path / "other.jsonl"
    other.write_bytes(b"".join(map(line, [{**entries[0], "id": "other"}, *entries[1:]])))
    second = read_pi_session(other)
    record = build_research_record([second, first])
    assert record == build_research_record([first, second])
    refs = [obs["ref"] for obs in record["observations"]]
    assert len(refs) == len(set(refs)) == 6
    assert len(record["summaries"]) == 2  # No independent cross-session accounting.
    with pytest.raises(ValueError, match="conflicting snapshots"):
        build_research_record([first, replace(first, source_prefix_sha256="different")])
    with pytest.raises(ValueError, match="deduplicated"):
        build_research_record([replace(first, observations=first.observations * 2)])
    assert observation_ref("a/b", "c") != observation_ref("a", "b/c")


def test_interrupted_session_and_duplicate_replay(workflow):
    path, entries = workflow
    baseline = build_research_record([read_pi_session(path)])
    tail = line({"type": "message", "id": "next", "message": {"role": "user"}})
    with path.open("ab") as stream:
        stream.write(line(entries[-1]))  # Exact duplicate does not inflate findings.
        stream.write(tail[:10])
    interrupted = build_research_record([read_pi_session(path)])
    assert interrupted["sources"][0]["ignored_partial_tail"] is True
    assert interrupted["summaries"] == baseline["summaries"]
    with path.open("ab") as stream:
        stream.write(tail[10:])
    recovered = build_research_record([read_pi_session(path)])
    assert len(recovered["observations"]) == 4
    assert len(recovered["findings"]) == 1


@pytest.mark.parametrize(
    "note,match",
    [
        (
            ResearchNote(
                id="x",
                kind="decision",
                origin="human_annotation",
                text="x",
                observation_refs=["absent"],
            ),
            "unavailable observation",
        ),
        (
            ResearchNote(
                id="x", kind="decision", origin="human_annotation", text="x", revises="absent"
            ),
            "earlier supplied note",
        ),
        (
            ResearchNote(id="x", kind="decision", origin="model_assisted", text="x"),
            "declared method",
        ),
    ],
)
def test_reject_unsupported_note_links(workflow, note, match):
    with pytest.raises(ValueError, match=match):
        build_research_record([read_pi_session(workflow[0])], notes=[note])


def test_private_and_public_exports_are_distinct(workflow, tmp_path):
    session = read_pi_session(workflow[0])
    note = ResearchNote(
        id="private-note",
        kind="intervention",
        origin="human_annotation",
        text="private person",
        evidence=[EvidenceRef(uri="file:///private", sha256="sha256:" + "b" * 64)],
    )
    public = write_research_export([session], tmp_path / "public", notes=[note])
    public_text = "\n".join(p.read_text() for p in public.iterdir())
    for secret in ("private", "SECRET", "unpublished", "result.csv", str(tmp_path)):
        # The manifest's privacy flag is not private research content.
        assert secret not in public_text.replace('"private": false', "")
    assert not (public / "research.json").exists()
    private = write_research_export([session], tmp_path / "private", notes=[note], private=True)
    record = json.loads((private / "research.json").read_text())
    assert "private finding" in json.dumps(record)
    assert "SECRET" not in json.dumps(record)  # Raw message bodies stay in the harness log.
    assert record["artifacts"][0]["state"] == "not_requested"
    assert json.loads((private / "publication.json").read_text()) == json.loads(
        (public / "publication.json").read_text()
    )
    for directory in (public, private):
        manifest = json.loads((directory / "manifest.json").read_text())
        for name, expected in manifest["files"].items():
            assert hashlib.sha256((directory / name).read_bytes()).hexdigest() == expected
    assert "assistant_messages" in (public / "summary.csv").read_text()
    assert "disclosure draft" in (public / "methods.md").read_text()
    assert private.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize(
    "change,state",
    [
        ("same", "preserved"),
        ("changed", "version_unavailable"),
        ("missing", "missing"),
        ("limit", "size_limit"),
    ],
)
def test_preserve_only_assessed_version(workflow, tmp_path, change, state):
    session = read_pi_session(workflow[0])
    artifact = tmp_path / "result.csv"
    original = artifact.read_bytes()
    if change == "changed":
        artifact.write_bytes(b"different")
    elif change == "missing":
        artifact.unlink()
    out = write_research_export(
        [session],
        tmp_path / "export",
        private=True,
        artifact_root=tmp_path,
        preserve_paths=["result.csv"],
        max_artifact_bytes=1 if change == "limit" else 1024,
    )
    (entry,) = json.loads((out / "research.json").read_text())["artifacts"]
    assert entry["state"] == state
    if state == "preserved":
        artifact.unlink()
        assert (out / entry["preserved"]).read_bytes() == original
    else:
        assert entry["preserved"] is None
        assert not (out / "artifacts").exists()


def test_boundaries_and_retry_after_interrupted_export(workflow, tmp_path, monkeypatch):
    session = read_pi_session(workflow[0])
    destination = tmp_path / "export"
    original = type(destination).write_text

    def interrupt(self, *args, **kwargs):
        if self.name == "methods.md":
            raise RuntimeError("simulated interruption")
        return original(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(type(destination), "write_text", interrupt)
        with pytest.raises(RuntimeError, match="interruption"):
            write_research_export([session], destination)
    assert not destination.exists()
    assert type(destination).write_text is original
    write_research_export([session], destination)
    with pytest.raises(FileExistsError):
        write_research_export([session], destination)
    with pytest.raises(ValueError, match="private=True"):
        write_research_export([session], tmp_path / "bad", preserve_paths=["result.csv"])
    with pytest.raises(ValueError, match="unassessed"):
        write_research_export(
            [session],
            tmp_path / "bad",
            private=True,
            artifact_root=tmp_path,
            preserve_paths=["secret.env"],
        )
    assert not (tmp_path / "bad").exists()


def test_reproduction_without_raw_log_rejects_bad_attribution(workflow, tmp_path):
    session = read_pi_session(workflow[0])
    out = write_research_export([session], tmp_path / "export", private=True)
    retained = json.loads((out / "research.json").read_text())
    workflow[0].unlink()
    rebuilt = reproduce_research_record(retained)
    assert rebuilt == {key: value for key, value in retained.items() if key != "artifacts"}
    retained["summaries"][0]["summary"]["tool_results"] = 999
    assert reproduce_research_record(retained)["summaries"][0]["summary"]["tool_results"] == 1
    retained["summaries"][0]["observation_refs"].pop()
    with pytest.raises(ValueError, match="unattributed"):
        reproduce_research_record(retained)
    retained["method"] = "unknown/v2"
    with pytest.raises(ValueError, match="unsupported"):
        reproduce_research_record(retained)


def test_preserved_content_is_deduplicated_within_byte_limit(workflow, tmp_path):
    session = read_pi_session(workflow[0])
    data = (tmp_path / "result.csv").read_bytes()
    (tmp_path / "alias.csv").write_bytes(data)
    finding = session.observations[-1].audit.findings[0]
    finding.evidence["alias"] = finding.evidence["result"].model_copy(update={"path": "alias.csv"})
    out = write_research_export(
        [session],
        tmp_path / "export",
        private=True,
        artifact_root=tmp_path,
        preserve_paths=["alias.csv", "result.csv"],
        max_artifact_bytes=len(data),
    )
    artifacts = json.loads((out / "research.json").read_text())["artifacts"]
    assert [a["state"] for a in artifacts] == ["preserved", "preserved"]
    assert len(list((out / "artifacts").iterdir())) == 1


def test_assessed_version_history_preserves_only_available_bytes(workflow, tmp_path):
    path, entries = workflow
    old = entries[-1]["data"]["audit"]["findings"][0]["evidence"]["result"]["sha256"]
    data = b"measurement,control\n2,0\n"
    (tmp_path / "result.csv").write_bytes(data)
    new_audit = json.loads(json.dumps(entries[-1]))
    new_audit["id"] = "v2"
    new_audit["parentId"] = "v"
    new_audit["data"]["audit"]["findings"][0]["evidence"]["result"]["sha256"] = hashlib.sha256(
        data
    ).hexdigest()
    with path.open("ab") as stream:
        stream.write(line(new_audit))
    out = write_research_export(
        [read_pi_session(path)],
        tmp_path / "export",
        private=True,
        artifact_root=tmp_path,
        preserve_paths=["result.csv"],
    )
    record = json.loads((out / "research.json").read_text())
    assert len(record["findings"]) == 2
    receipts = {a["sha256"]: a for a in record["artifacts"]}
    assert receipts[old]["state"] == "version_unavailable"
    assert receipts[hashlib.sha256(data).hexdigest()]["state"] == "preserved"


def test_documented_synthetic_demonstration(tmp_path, monkeypatch):
    repository = Path(__file__).resolve().parents[1]
    documentation = (repository / "examples/provenance/README.md").read_text()
    code = documentation.split("```python\n", 1)[1].split("```", 1)[0]
    shutil.copytree(repository / "examples/verification", tmp_path / "examples/verification")
    monkeypatch.chdir(tmp_path)
    exec(compile(code, "examples/provenance/README.md", "exec"), {})
    demo = tmp_path / ".kestrel/provenance-demo"
    private = json.loads((demo / "private/research.json").read_text())
    assert len(private["findings"]) == 2
    assert all(a["state"] == "preserved" for a in private["artifacts"])
    assert len(private["observations"]) == 3
    assert not (demo / "publication/research.json").exists()


def test_symlink_escape_is_rejected(workflow, tmp_path):
    session = read_pi_session(workflow[0])
    root = tmp_path / "root"
    root.mkdir()
    (root / "result.csv").symlink_to(tmp_path / "result.csv")
    with pytest.raises(ValueError, match="outside"):
        write_research_export(
            [session],
            tmp_path / "bad",
            private=True,
            artifact_root=root,
            preserve_paths=["result.csv"],
        )
    assert not (tmp_path / "bad").exists()
