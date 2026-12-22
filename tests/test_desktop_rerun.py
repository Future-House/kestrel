"""Offline desktop hook envelopes for the synthetic Fellows endpoint amendment."""

import copy
import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from kestrel.cli import app
from kestrel.integrations.rerun_review import read_reviews, reconcile_trace, review_hook
from kestrel.verification import run as workflow
from tests.test_confirmatory_rerun import (
    FIXTURE,
    approve,
    calculate,
    runner,
    submit,
    substitute_pi,
)
from tests.test_confirmatory_rerun import pilot as pilot

SESSION = "629d3a53-a5cf-4c14-aa20-325fed1b4e82"
CONFIG = {
    "claude-code": ".claude/settings.local.json",
    "codex": ".codex/hooks.json",
    "antigravity": ".agents/hooks.json",
}


def envelope(root, harness, name, step, *, edit=False):
    if harness == "antigravity":
        return {
            "hookEventName": "PostToolUse",
            "cwd": str(root),
            "workspacePaths": [str(root)],
            "conversationId": SESSION,
            "stepIdx": step,
            "transcriptPath": str(
                root.parent
                / ".gemini/antigravity/brain"
                / SESSION
                / ".system_generated/logs/transcript.jsonl"
            ),
            "toolCall": {
                "name": "edit_file" if edit else "write_file",
                "args": {"Path": name},
                "id": str(step),
            },
            "result": "Native result",
        }
    event = {
        "hook_event_name": "PostToolUse",
        "cwd": str(root),
        "session_id": SESSION,
        "tool_name": "Edit" if edit else "Write",
        "tool_use_id": str(step),
        "tool_input": {"file_path": str(root / name)},
    }
    if harness == "codex":
        rollout = root.parent / "codex/sessions/rollout-1.jsonl"
        rollout.parent.mkdir(parents=True, exist_ok=True)
        output = f"Success. Updated the following files:\nM {name}\n"
        meta = {
            "type": "session_meta",
            "payload": {
                "id": SESSION,
                "session_id": SESSION,
                "history_mode": "paginated",
                "cli_version": "0.179.0-alpha.5.1",
            },
        }
        target = {"type": "update"}
        completion = {
            "type": "event_msg",
            "payload": {
                "type": "item_completed",
                "thread_id": SESSION,
                "turn_id": "turn",
                "item": {
                    "type": "FileChange",
                    "id": str(step),
                    "status": "completed",
                    "stdout": output,
                    "stderr": "",
                    "changes": {str(root / name): target},
                },
            },
        }
        rollout.write_text("".join(json.dumps(row) + "\n" for row in [meta, completion]))
        event.update(
            tool_name="apply_patch",
            tool_target_is_remote=False,
            transcript_path=str(rollout),
            turn_id="turn",
            tool_response="Exit code: 0\nWall time: 0.1 seconds\nOutput:\n" + output,
            tool_input={
                "command": f"*** Begin Patch\n*** Update File: {name}\n@@\n-x\n+y\n*** End Patch"
            },
        )
    return event


@pytest.fixture
def prepare(pilot, monkeypatch):
    root = pilot[0]
    monkeypatch.setenv("HOME", str(root.parent))
    monkeypatch.setenv("CODEX_HOME", str(root.parent / "codex"))
    return root, pilot[1], root.parent / "proposal-reviews.jsonl"


@pytest.mark.parametrize("harness", CONFIG)
def test_clean_review_and_operator_handoff(harness, prepare, pilot, monkeypatch):
    root, project, journal = prepare
    install = runner.invoke(app, ["run", "proposal-hook", harness, str(journal), "--apply"])
    assert install.exit_code == 0, (install.output, install.exception)
    settings = json.loads((root / CONFIG[harness]).read_text())
    key = "kestrel-rerun-review" if harness == "antigravity" else "hooks"
    command = settings[key]["PostToolUse"][0]["hooks"][0]["command"]

    def invoke(name, step, edit=False):
        raw = json.dumps(envelope(root, harness, name, step, edit=edit))
        result = subprocess.run(
            shlex.split(command.split(" # kestrel-managed-")[0]),
            input=raw,
            text=True,
            capture_output=True,
            check=True,
            timeout=15,
        )
        return json.loads(result.stdout)

    (root / "confirmation-windows.csv").unlink()
    (root / "confirmation-source.json").unlink()
    (root / "explore.txt").write_text("exploratory note")
    assert invoke("explore.txt", 0) == {}
    assert not journal.exists()
    response = invoke("proposal.json", 1)
    assert "3 reported values" in json.dumps(response)
    assert invoke("proposal.json", 2, edit=True) == {}
    reviews = read_reviews(journal)
    assert [row.feedback for row in reviews] == ["emitted", "unchanged"]
    assert [row.context_bytes for row in reviews] == [
        118 if harness == "antigravity" else 116,
        0,
    ]
    assert all(row.checks.audit.findings[0].status == "passed" for row in reviews)
    assert all(row.review_digest is None for row in reviews)

    status = runner.invoke(app, ["run", "status", "--project", str(project)])
    assert "62.5 reported, 62.5 saved source" in status.output
    assert "reviewed_digest" not in status.output

    # The operator copies the exact reviewed bytes to a separate runner workspace.
    private = pilot[2].parent / "runner-project"
    shutil.copytree(FIXTURE, private)
    shutil.copyfile(root / "proposal.json", private / "proposal.json")
    snapshot = shutil.copyfile(journal, pilot[2].parent / "desktop-reviews.jsonl")
    private_project = private / project.name
    _, version = workflow.project_version(private_project)
    run_pilot = private, private_project, pilot[2], pilot[3], version
    monkeypatch.chdir(private)
    launches = substitute_pi(monkeypatch, calculate)

    def start(name, with_approval=True):
        args = [
            "run",
            "start",
            str(pilot[2].parent / name),
            "--mode",
            "confirm",
            "--prompt",
            pilot[3],
            "--proposal-reviews",
            str(snapshot),
        ]
        if with_approval:
            args += ["--approval", str(pilot[2])]
        return runner.invoke(app, args)

    assert start("missing", False).exit_code != 0
    assert approve(run_pilot).exit_code == 0
    source = private / "confirmation-windows.csv"
    original = source.read_bytes()
    source.write_bytes(original + b"c6,4,2\n")
    assert start("stale").exit_code != 0
    assert not launches
    source.write_bytes(original)
    proposal = private / "proposal.json"
    proposal_bytes = proposal.read_bytes()
    decision_bytes = pilot[2].read_bytes()
    proposal.write_bytes(proposal_bytes + bytes([10]))
    pilot[2].unlink()
    assert approve(run_pilot).exit_code == 0
    mismatch = start("stale-handoff")
    assert mismatch.exit_code != 0 and "Desktop proposal journal does not end" in mismatch.output
    proposal.write_bytes(proposal_bytes)
    pilot[2].write_bytes(decision_bytes)
    result = start("desktop-handoff")
    assert result.exit_code == 0, (result.output, result.exception)
    assert len(launches) == 1
    path = pilot[2].parent / "desktop-handoff/run.json"
    completed = workflow.Run.model_validate_json(path.read_bytes())
    assert completed.proposal_reviews == reviews
    assert completed.preflight.status == completed.confirmation_checks.status == "complete"
    assert submit(run_pilot, "desktop-handoff").exit_code == 0
    dashboard = pilot[2].parent / "review.html"
    exported = runner.invoke(app, ["run", "review", str(dashboard), "--run", str(path)])
    assert exported.exit_code == 0, (exported.output, exported.exception)
    html = dashboard.read_text()
    assert "Desktop proposal reviews" in html
    assert '"feedback": "unchanged"' in html
    if reviews[0].transcript:
        assert reviews[0].transcript not in html
    (private / "confirmation.json").write_text('{"percent_lower":100}')
    assert submit(run_pilot, "desktop-handoff").exit_code != 0


@pytest.mark.parametrize("harness", CONFIG)
def test_seeded_changes_budget_and_unavailable_audit(harness, prepare, monkeypatch):
    root, project, journal = prepare
    proposal = root / "proposal.json"

    def review(step):
        return review_hook(
            json.dumps(envelope(root, harness, proposal.name, step)).encode(),
            project,
            journal,
            harness,
        )

    for i in range(1, 8):
        proposal.write_text(json.dumps({"lower": i, "paired": 8, "percent_lower": 12.5 * i}))
        review(i)
    rows = read_reviews(journal)
    assert len(rows) == 7
    assert rows[1].fingerprint != rows[0].fingerprint
    assert rows[0].feedback == rows[1].feedback == "emitted"
    assert rows[-1].feedback == "budget"
    assert sum(row.context_bytes for row in rows) <= 320
    assert all(row.checks.audit for row in rows)

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", timeout)
    review(8)
    assert "deadline" in read_reviews(journal)[-1].checks.detail


def test_antigravity_missing_result_is_recorded_and_cli_is_excluded(prepare):
    root, project, journal = prepare
    event = envelope(root, "antigravity", "proposal.json", 1)
    cli = copy.deepcopy(event)
    cli["transcriptPath"] = cli["transcriptPath"].replace("/antigravity/", "/antigravity-cli/")
    assert review_hook(json.dumps(cli).encode(), project, journal, "antigravity") == {}
    assert not journal.exists()
    event.pop("result")
    assert review_hook(json.dumps(event).encode(), project, journal, "antigravity") == {}
    (row,) = read_reviews(journal)
    assert row.feedback == "unavailable" and row.checks.status == "complete"


@pytest.mark.parametrize(
    ("harness", "global_hook"),
    [("codex", False), ("codex", True), ("claude-code", False)],
)
def test_bundled_engine_offline(tmp_path, harness, global_hook, monkeypatch):
    """Use a loopback scripted provider with no account or global configuration."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    binary = os.environ.get(
        "KESTREL_PILOT_CODEX_BIN" if harness == "codex" else "KESTREL_PILOT_CLAUDE_BIN"
    )
    if not binary:
        pytest.skip("set the installed bundled engine path for a loopback smoke")
    root = shutil.copytree(FIXTURE, tmp_path / "study").resolve()
    draft = (root / "proposal.json").read_text()
    (root / "proposal.json").unlink()
    home = tmp_path / "home"
    home.mkdir()
    journal = tmp_path / "journal.jsonl"
    requests = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            step = len(requests)
            if step > 4:
                self.send_error(500)
                return
            writing = step <= 3
            name = "explore.txt" if step == 1 else "proposal.json"
            contents = "exploratory note" if step == 1 else draft.rstrip("\n")
            call_id = f"offline-save-{step}"
            if harness == "codex":
                if step < 3:
                    patch = f"*** Add File: {name}\n" + "".join(
                        f"+{line}\n" for line in contents.splitlines()
                    )
                else:
                    lines = contents.splitlines()
                    patch = f"*** Update File: {name}\n@@\n-{lines[-1]}\n+{lines[-1]}\n"
                item = (
                    {
                        "type": "custom_tool_call",
                        "call_id": call_id,
                        "name": "apply_patch",
                        "input": "*** Begin Patch\n" + patch + "*** End Patch",
                    }
                    if writing
                    else {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "Offline fixture complete."}],
                    }
                )
                events = [
                    {"type": "response.created", "response": {"id": call_id}},
                    {"type": "response.output_item.done", "item": item},
                    {"type": "response.completed", "response": {"id": call_id}},
                ]
            else:
                block = (
                    {"type": "tool_use", "id": call_id, "name": "Write", "input": {}}
                    if writing
                    else {"type": "text", "text": ""}
                )
                delta = (
                    {
                        "type": "input_json_delta",
                        "partial_json": json.dumps(
                            {"file_path": str(root / name), "content": contents}
                        ),
                    }
                    if writing
                    else {"type": "text_delta", "text": "Offline fixture complete."}
                )
                events = [
                    {
                        "type": "message_start",
                        "message": {
                            "id": call_id,
                            "type": "message",
                            "role": "assistant",
                            "model": body.get("model"),
                            "content": [],
                            "stop_reason": None,
                            "usage": {"input_tokens": 5, "output_tokens": 1},
                        },
                    },
                    {"type": "content_block_start", "index": 0, "content_block": block},
                    {"type": "content_block_delta", "index": 0, "delta": delta},
                    {"type": "content_block_stop", "index": 0},
                    {
                        "type": "message_delta",
                        "delta": {
                            "stop_reason": "tool_use" if writing else "end_turn",
                        },
                        "usage": {"output_tokens": 1},
                    },
                    {"type": "message_stop"},
                ]
            data = "".join(
                f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        endpoint = f"http://127.0.0.1:{server.server_port}"
        env = {"PATH": os.environ["PATH"], "HOME": str(home), "KESTREL_SKIP_DOTENV": "1"}
        if global_hook:
            monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))
            journal, config = _install_global_fixture(root)
            assert not (root / CONFIG[harness]).exists()
        else:
            install = runner.invoke(
                app,
                [
                    "run",
                    "proposal-hook",
                    harness,
                    str(journal),
                    "--apply",
                    "--project",
                    str(root / "kestrel.verify.json"),
                ],
            )
            assert install.exit_code == 0, (install.output, install.exception)
            config = root / CONFIG[harness]
        # Retain the actual native envelopes alongside the native trace for diagnosis.
        settings = json.loads(config.read_text())
        hook = settings["hooks"]["PostToolUse"][0]["hooks"][0]
        capture = shlex.quote(str(tmp_path / "envelopes.jsonl"))
        hook["command"] = f"{{ tee -a {capture}; printf '\\n' >> {capture}; }} | " + hook["command"]
        config.write_text(json.dumps(settings))
        if harness == "codex":
            state = home / ".codex"
            state.mkdir(exist_ok=True)
            env["CODEX_HOME"] = str(state)
            subprocess.run(["git", "init", "-q"], cwd=root, env=env, check=True)
            (state / "config.toml").write_text(
                'model_provider = "offline"\nmodel = "gpt-5.5"\n'
                f'[projects.{json.dumps(str(root))}]\ntrust_level = "trusted"\n'
                '[model_providers.offline]\nname = "Fixture"\n'
                f'base_url = "{endpoint}/v1"\nwire_api = "responses"\n'
                "requires_openai_auth = false\nrequest_max_retries = 0\n"
            )
            command = [
                binary,
                "exec",
                "--sandbox",
                "workspace-write",
                "--json",
                "--dangerously-bypass-hook-trust",
                "Run the offline endpoint proposal workflow.",
            ]
        else:
            state = home / ".claude"
            env.update(
                CLAUDE_CONFIG_DIR=str(state),
                ANTHROPIC_BASE_URL=endpoint,
                ANTHROPIC_API_KEY="offline-fixture",
                CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
                DISABLE_TELEMETRY="1",
                DISABLE_ERROR_REPORTING="1",
            )
            command = [
                binary,
                "-p",
                "Run the offline endpoint proposal workflow.",
                "--model",
                "claude-sonnet-4-5",
                "--tools",
                "Write",
                "--allowedTools=Write",
                "--output-format",
                "json",
                "--strict-mcp-config",
            ]
        try:
            result = subprocess.run(
                command,
                cwd=root,
                env=env,
                text=True,
                capture_output=True,
                timeout=45,
                stdin=subprocess.DEVNULL,
            )
        finally:
            server.shutdown()
            thread.join(timeout=5)
    (tmp_path / "engine.log").write_text(result.stdout + result.stderr)
    (tmp_path / "requests.json").write_text(json.dumps(requests))
    assert result.returncode == 0, result.stderr or result.stdout
    reviews = read_reviews(journal)
    assert [row.context_bytes for row in reviews] == [116, 0]
    assert "3 reported values match the saved source" in json.dumps(requests[2])
    assert all(row.checks.status == "complete" for row in reviews)
    trace = Path(reviews[0].transcript)
    reconcile_trace(trace, reviews)
    assert [row.delivery for row in reviews] == ["recorded", "unverified"]
    altered = tmp_path / trace.name
    altered.write_text(
        "".join(
            line
            for line in trace.read_text().splitlines(keepends=True)
            if "3 reported values match the saved source" not in line
        )
    )
    reconcile_trace(altered, reviews)
    assert reviews[0].delivery == "missing"


def _global(*args):
    result = runner.invoke(app, ["run", "codex-proposals", *args])
    assert result.exit_code == 0, (result.output, result.exception)
    return result.output


def _enroll(root):
    output = _global("enroll", "--project", str(root / "kestrel.verify.json"))
    return Path(
        next(
            line.removeprefix("Journal ")
            for line in output.splitlines()
            if line.startswith("Journal ")
        )
    )


def _install_global_fixture(root):
    _global("install", "--apply")
    return _enroll(root), Path(os.environ["CODEX_HOME"]) / "hooks.json"


def test_global_install_routes_only_enrolled_projects(tmp_path, monkeypatch):
    home = tmp_path.resolve() / "codex"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    first, second, outside = [
        shutil.copytree(FIXTURE, tmp_path.resolve() / name)
        for name in ("first", "second", "unregistered")
    ]
    config = home / "hooks.json"
    existing = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "true"}]}]}}
    config.write_text(json.dumps(existing))
    _global("install")
    assert json.loads(config.read_text()) == existing
    journal, _ = _install_global_fixture(first)
    again = config.read_bytes()
    other_journal = _enroll(second)
    _global("install", "--apply")
    assert config.read_bytes() == again
    assert journal != other_journal
    assert str(journal) in _global("status")

    (group,) = json.loads(config.read_text())["hooks"]["PostToolUse"]
    command = group["hooks"][0]["command"]

    def invoke(root, step):
        event = envelope(root, "codex", "proposal.json", step)
        completed = subprocess.run(
            ["/bin/sh", "-c", command],
            cwd=root,
            input=json.dumps(event),
            capture_output=True,
            check=True,
            text=True,
            timeout=15,
        )
        return json.loads(completed.stdout)

    # A global command must safely ignore unregistered directories even if
    # Python imports in that directory could shadow the installed package.
    (outside / "kestrel.py").write_text("raise AssertionError('workspace module imported')")
    assert invoke(outside, 1) == {}
    assert invoke(first, 1)
    assert invoke(second, 1)
    assert invoke(first, 2) == {}
    assert [r.context_bytes for r in read_reviews(journal)] == [116, 0]
    assert [r.context_bytes for r in read_reviews(other_journal)] == [116]
    _global("enroll", "--remove", "--project", str(first / "kestrel.verify.json"))
    assert invoke(first, 3) == {}
    assert len(read_reviews(journal)) == 2
    _global("uninstall", "--apply")
    assert json.loads(config.read_text()) == existing
