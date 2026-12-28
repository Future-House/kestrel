import hashlib
import json
import uuid

from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.integrations.claude_handoff import handoff_hook
from kestrel.verification.sequence_handoff import SEQUENCE_PREFIX


def project_manifest(directory):
    path = directory / "kestrel.verify.json"
    path.write_text(json.dumps({
        "schema_version": "kestrel.verification_project/v1",
        "objective": "Preserve a synthetic GFP assay handoff.",
        "outputs": ["training.jsonl"],
        "protocol": {
            "id": "gfp-handoff", "version": 1,
            "requirements": [{
                "id": "preserve-sequence", "applies_to": "export",
                "obligation": "All source sequences, IDs, and scores survive.",
                "verifier": "fluorescence_sft_handoff/v1",
            }],
        },
        "subjects": [{
            "kind": "export", "id": "export",
            "evidence": {"reference": "source.csv", "delivered": "training.jsonl"},
        }],
    }))
    return path


def test_claude_handoff_lifecycle(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("kestrel.installation._find_executable", lambda _: "claude")
    project_manifest(tmp_path)
    settings = tmp_path / ".claude/settings.local.json"
    settings.parent.mkdir()
    existing = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "true"}]}]}}
    settings.write_text(json.dumps(existing))

    cli = CliRunner()
    args = ["init", "--agent", "claude-code", "--project", "--handoff"]
    preview = cli.invoke(app, args)
    assert preview.exit_code == 0, preview.output
    assert json.loads(settings.read_text()) == existing

    installed = cli.invoke(app, [*args, "--apply"])
    assert installed.exit_code == 0, installed.output
    hooks = json.loads(settings.read_text())["hooks"]
    assert "--handoff-sha256" in hooks["Stop"][1]["hooks"][0]["command"]
    assert hooks["Stop"][0] == existing["hooks"]["Stop"][0]
    assert hooks["PostToolUse"][0]["matcher"] == "Write|Edit|MultiEdit|NotebookEdit"
    status = cli.invoke(app, ["status", "--agent", "claude-code"])
    assert status.exit_code == 0, status.output
    assert "handoff audit: up to date" in status.output

    removed = cli.invoke(app, ["uninstall", "--agent", "claude-code", "--apply"])
    assert removed.exit_code == 0, removed.output
    assert json.loads(settings.read_text()) == existing


def test_claude_stop_records_failed_and_recovered_dataset_without_advice(tmp_path, monkeypatch):
    root = tmp_path / "study"
    root.mkdir()
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    manifest = project_manifest(root)
    digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    (root / "source.csv").write_text("variant_id,sequence,fluorescence_score\ngfp-1,ACDE,1.25\n")
    delivery = root / "training.jsonl"
    session = str(uuid.uuid4())
    event = {"hook_event_name": "Stop", "cwd": str(root), "session_id": session}

    def publish(sequence):
        delivery.write_text(
            json.dumps({"variant_id": "gfp-1", "messages": [
                {"role": "user", "content": SEQUENCE_PREFIX + sequence},
                {"role": "assistant", "content": "1.25"},
            ]}) + "\n"
        )

    def run(**fields):
        return handoff_hook(json.dumps({**event, **fields}).encode(), manifest, digest, None)

    assert run(hook_event_name="PostToolUse") == {}
    assert run(cwd=str(tmp_path)) == {}
    assert "verification incomplete" in run()["systemMessage"]
    publish("")
    warning = run()
    assert set(warning) == {"systemMessage"}
    assert "flagged 1 handoff" in warning["systemMessage"]
    assert run() == {}
    publish("ACDE")
    assert run() == {}

    receipts = [json.loads(path.read_text()) for path in state.rglob("*.json")]
    assert sorted(record["findings"][0]["status"] for record in receipts) == [
        "failed", "passed", "unverified",
    ]
    manifest.write_text(manifest.read_text() + "\n")
    assert "Reapprove" in run()["systemMessage"]
