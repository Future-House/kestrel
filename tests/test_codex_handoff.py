"""Synthetic GFP fluorescence curation controls modeled on the Fellows workflow."""

import hashlib
import json
import shlex
import subprocess
import sys
from uuid import uuid4

import pytest
from typer.testing import CliRunner

from kestrel import installation
from kestrel.integrations.codex_handoff import handoff_hook
from kestrel.integrations.codex_session import read_codex_session


@pytest.fixture
def study(tmp_path, monkeypatch):
    root = tmp_path / "synthetic-gfp"
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setattr(installation, "_find_executable", lambda _: "codex")
    home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    (home / "sessions").mkdir(parents=True)
    manifest = root / "kestrel.verify.json"
    manifest.write_text(json.dumps({
        "schema_version": "kestrel.verification_project/v1",
        "objective": "Preserve the synthetic GFP assay variants in a training export.",
        "outputs": ["training.jsonl"],
        "protocol": {"id": "synthetic-gfp", "version": 1, "requirements": [
            {"id": "source", "applies_to": "assay", "verifier": "artifact_identity/v1",
             "obligation": "Preserve the original assay bytes."},
            {"id": "variants", "applies_to": "export", "verifier": "fluorescence_sft_handoff/v1",
             "obligation": "Preserve each source sequence and score."},
        ]},
        "subjects": [
            {"id": "source", "kind": "assay",
             "evidence": {"artifact": "assay.csv", "identity": "identity.json"}},
            {"id": "export", "kind": "export",
             "evidence": {"reference": "assay.csv", "delivered": "training.jsonl"}},
        ],
    }))
    return manifest, home


def cli(*args):
    result = CliRunner().invoke(installation.app, [*args, "--agent", "codex"])
    assert result.exit_code == 0, (result.output, result.exception)
    return result.output


def install(*options):
    cli("init", "--project", "--handoff", "--apply", *options)


def script_export(root, *, seed=None, rows=2):
    """Run a synthetic curator separately from the verifier with an optional seeded fault."""
    script = root / "curate.py"
    from kestrel.verification.sequence_handoff import SEQUENCE_PREFIX

    script.write_text(f"prefix = {SEQUENCE_PREFIX!r}\n" + """
import csv, json, sys
from pathlib import Path
n, seed = sys.argv[1:]
with open("assay.csv", "w") as source:
    source.write("variant_id,sequence,fluorescence_score\\n")
    for i in range(int(n)):
        source.write(f"synthetic-{i:06},{'ACDE' * 59},1.25\\n")
with open("assay.csv", newline="") as source, open("training.jsonl", "w") as output:
    for index, row in enumerate(csv.DictReader(source)):
        seq = row["sequence"]
        if index == 0 and seed == "blank":
            seq = ""
        if index == 0 and seed == "short":
            seq = seq[:-1]
        output.write(json.dumps({"variant_id": row["variant_id"], "messages": [
            {"role": "user", "content": prefix + seq},
            {"role": "assistant", "content": row["fluorescence_score"]},
        ]}) + "\\n")
""")
    subprocess.run([sys.executable, script, str(rows), seed or "clean"], cwd=root, check=True)
    source = (root / "assay.csv").read_bytes()
    (root / "identity.json").write_text(json.dumps({
        "uri": "fixture:assay.csv", "sha256": f"sha256:{hashlib.sha256(source).hexdigest()}",
    }))


def native_turn(manifest, home):
    session, turn = str(uuid4()), str(uuid4())
    path = home / "sessions" / f"rollout-synthetic-{session}.jsonl"

    def append(kind, **payload):
        with path.open("a") as stream:
            stream.write(json.dumps({"type": kind, "payload": payload}) + "\n")

    append("session_meta", id=session, session_id=session, history_mode="paginated",
           cli_version="0.180.0-alpha.5.1", cwd=str(manifest.parent))
    append("event_msg", type="task_started", turn_id=turn, root_turn_id=turn)
    event = {
        "session_id": session, "turn_id": turn, "transcript_path": str(path),
        "cwd": str(manifest.parent), "stop_hook_active": False,
    }

    def complete():
        append("event_msg", type="task_complete", turn_id=turn, root_turn_id=turn)

    return path, event, complete


def invoke(manifest, event, *, phase="Stop", pin=None, **kwargs):
    if pin is None:
        pin = hashlib.sha256(manifest.read_bytes()).hexdigest()
    return handoff_hook(
        json.dumps(event | {"hook_event_name": phase}).encode(),
        manifest, pin, kwargs.pop("approval", None), **kwargs,
    )


def handoff(path):
    checks = [x for x in read_codex_session(path).observations if x.id.startswith("codex-handoff:")]
    assert len(checks) == 1
    assert checks[0].tool_result_id is None and checks[0].tool_name is None
    return checks[0]


def test_project_opt_in_preserves_patch_and_foreign_hooks(study):
    manifest, _ = study
    settings = manifest.parent / ".codex/hooks.json"
    settings.parent.mkdir()
    foreign = {"hooks": [{"type": "command", "command": "true"}]}
    settings.write_text(json.dumps({"hooks": {"Stop": [foreign]}}))
    cli("init", "--project", "--apply")
    patch = json.loads(settings.read_text())["hooks"]["PostToolUse"]
    assert "disabled" in cli("status")
    assert "Preview only" in cli("init", "--project", "--handoff")
    assert json.loads(settings.read_text())["hooks"]["Stop"] == [foreign]
    install()
    hooks = json.loads(settings.read_text())["hooks"]
    assert hooks["PostToolUse"] == patch
    assert hooks["Stop"][0] == foreign
    assert "--mode" not in shlex.split(hooks["Stop"][1]["hooks"][0]["command"])
    assert "handoff audit: up to date" in cli("status")
    before = settings.read_bytes()
    manifest.write_text(manifest.read_text() + "\n")
    assert "verification incomplete" in cli("status")
    cli("init", "--project", "--apply")
    assert settings.read_bytes() == before
    hooks["Stop"][1]["hooks"][0]["timeout"] = 31
    settings.write_text(json.dumps({"hooks": hooks}))
    refused = CliRunner().invoke(installation.app, ["uninstall", "--agent", "codex", "--apply"])
    assert refused.exit_code == 1 and "Modified or duplicate" in refused.output
    settings.write_bytes(before)
    cli("uninstall", "--apply")
    assert json.loads(settings.read_text()) == {"hooks": {"Stop": [foreign]}}


def test_streaming_script_export_binds_input_and_output_digests(study):
    manifest, home = study
    install()
    path, event, complete = native_turn(manifest, home)
    assert invoke(manifest, event, phase="UserPromptSubmit") == {}
    script_export(manifest.parent, rows=5000)
    output = manifest.parent / "training.jsonl"
    assert output.stat().st_size > 1_048_576
    assert invoke(manifest, event) == {}
    assert not read_codex_session(path).observations
    complete()
    check = handoff(path)
    assert check.audit.changed_path is None
    assert all(f.status == "passed" for f in check.audit.findings)
    source, export = check.audit.findings
    assert source.evidence["artifact"].sha256 == export.evidence["reference"].sha256
    assert export.evidence["delivered"].sha256 == hashlib.sha256(output.read_bytes()).hexdigest()


@pytest.mark.parametrize("seed", ["blank", "short"])
def test_seeded_sequence_loss_preserves_row_count_but_warns(study, seed):
    manifest, home = study
    install()
    path, event, complete = native_turn(manifest, home)
    script_export(manifest.parent, seed=seed)
    assert len((manifest.parent / "assay.csv").read_text().splitlines()) - 1 == 2
    assert len((manifest.parent / "training.jsonl").read_text().splitlines()) == 2
    warning = invoke(manifest, event)
    assert set(warning) == {"systemMessage"}
    assert "confirmed 1 handoff integrity violation" in warning["systemMessage"]
    assert invoke(manifest, event) == {}
    complete()
    source, export = handoff(path).audit.findings
    assert source.status == "passed" and export.status == "failed"
    assert "The sequence differs" in export.detail


def test_missing_output_and_receipt_are_incomplete(study):
    manifest, home = study
    install()
    path, event, complete = native_turn(manifest, home)
    script_export(manifest.parent)
    (manifest.parent / "training.jsonl").unlink()
    invoke(manifest, event, phase="UserPromptSubmit")
    assert "verification incomplete" in invoke(manifest, event)["systemMessage"]
    complete()
    check = handoff(path)
    assert check.monitor_outcome == "unavailable"
    assert check.audit.findings[1].evidence["delivered"].state == "missing"
    receipt, = path.with_suffix(".kestrel").rglob("*.stop.json")
    receipt.unlink()
    check = handoff(path)
    assert check.audit is None and check.monitor_reason == "codex_handoff_receipt_missing"


def test_unregistered_or_unrelated_cwd_records_nothing(study, tmp_path):
    manifest, home = study
    path, event, complete = native_turn(manifest, home)
    assert invoke(manifest, event) == {}
    install()
    assert invoke(manifest, event | {"cwd": str(tmp_path)}) == {}
    sibling = manifest.parent / "unregistered-nested-study"
    sibling.mkdir()
    (sibling / "kestrel.verify.json").write_bytes(manifest.read_bytes())
    assert invoke(manifest, event | {"cwd": str(sibling)}) == {}
    complete()
    assert not path.with_suffix(".kestrel").exists()
    assert not read_codex_session(path).observations


def test_external_approval_and_advice_are_explicit(study, tmp_path):
    from kestrel.verification.run import app, project_version

    manifest, home = study
    _, version = project_version(manifest)
    approval = tmp_path / "approval.json"
    result = CliRunner().invoke(app, [
        "approve", str(approval), "--project", str(manifest),
        "--reviewed-digest", version.project_sha256, "--by", "Synthetic GFP fixture operator",
    ])
    assert result.exit_code == 0, result.output
    install("--approval", str(approval), "--handoff-advisory")
    path, event, complete = native_turn(manifest, home)
    script_export(manifest.parent, seed="short")
    assert invoke(manifest, event, approval=approval, advisory=True)["decision"] == "block"
    assert invoke(
        manifest, event | {"stop_hook_active": True}, approval=approval, advisory=True,
    ) == {}
    pin = hashlib.sha256(manifest.read_bytes()).hexdigest()
    manifest.write_text(manifest.read_text() + "\n")
    warning = invoke(manifest, event, pin=pin, approval=approval, advisory=True)
    assert set(warning) == {"systemMessage"}
    assert "verification incomplete" in warning["systemMessage"]
    complete()
    assert handoff(path).audit is None


def test_native_patch_and_handoff_have_distinct_records(study):
    from kestrel.integrations.command_hooks import feedback_hook

    manifest, home = study
    install()
    rollout, event, complete = native_turn(manifest, home)
    script_export(manifest.parent)
    output = manifest.parent / "training.jsonl"
    patch = "*** Begin Patch\n*** Add File: training.jsonl\n" + "".join(
        "+" + line for line in output.read_text().splitlines(keepends=True)
    ) + "*** End Patch"
    stdout = "Success. Updated the following files:\nA training.jsonl\n"
    with rollout.open("a") as stream:
        stream.write(json.dumps({"type": "event_msg", "payload": {
            "type": "item_completed", "thread_id": event["session_id"],
            "turn_id": event["turn_id"], "item": {
                "id": "patch-gfp-export", "type": "FileChange", "status": "completed",
                "stdout": stdout, "stderr": "", "changes": {str(output): {"type": "add"}},
            },
        }}) + "\n")
    observation, response = feedback_hook(json.dumps(event | {
        "hook_event_name": "PostToolUse", "tool_name": "apply_patch",
        "tool_use_id": "patch-gfp-export", "tool_target_is_remote": False,
        "tool_input": {"command": patch},
        "tool_response": "Exit code: 0\nWall time: 0 seconds\nOutput:\n" + stdout,
    }).encode(), manifest, harness="codex")
    assert response == {} and observation.audit.changed_path == "training.jsonl"
    assert invoke(manifest, event) == {}
    complete()
    checks = [x for x in read_codex_session(rollout).observations if x.kind == "verification"]
    patch_check, handoff_check = checks
    assert patch_check.tool_result_id and patch_check.tool_call_id == "patch-gfp-export"
    assert handoff_check.tool_result_id is None and handoff_check.audit.changed_path is None
    assert patch_check.record.sha256 != handoff_check.record.sha256
