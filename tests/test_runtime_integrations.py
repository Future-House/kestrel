"""Adapter contracts; real-process tests use offline providers, never paid APIs."""

import hashlib
import json
import os
import queue
import shlex
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from kestrel.integrations.codex_session import read_codex_session
from kestrel.integrations.command_hooks import feedback_hook, observe_hook
from kestrel.integrations.pi_session import read_pi_session
from kestrel.reports.provenance import read_record_bytes, reproduce_research_record
from kestrel.verification import Project, audit
from kestrel.verification.builtins import BUILTINS

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "verification"
EXTENSION = ROOT / "src/kestrel/verification/pi.ts"
PROVIDER = ROOT / "tests/fixtures/runtime_pi_provider.ts"


def hook(root, **overrides):
    return json.dumps(
        {
            "session_id": "session-a",
            "hook_event_name": "PostToolUse",
            "cwd": str(root),
            "tool_name": "Write",
            "tool_use_id": "tool-a",
            "tool_input": {"file_path": "citation.json"},
            "tool_response": {"original": "retained"},
            **overrides,
        }
    ).encode()


@pytest.mark.parametrize(
    "event,kind,failed",
    [
        ("SessionStart", "session_start", None),
        ("SessionEnd", "session_shutdown", None),
        ("PostToolUseFailure", "tool_result", True),
        ("PreToolUse", "tool_call", None),
        ("Stop", "agent_stop", None),
        ("SubagentStop", "subagent_stop", None),
        ("PreCompact", "before_compaction", None),
    ],
)
def test_hook_observations_keep_source_without_copying_payload(tmp_path, event, kind, failed):
    raw = hook(tmp_path, hook_event_name=event)
    obs = observe_hook(raw, harness="claude-code")
    assert (obs.kind, obs.failed, obs.parent_id) == (kind, failed, None)
    assert obs.record.sha256 == hashlib.sha256(raw).hexdigest()
    assert obs.usage is None
    assert "retained" not in obs.model_dump_json()
    assert observe_hook(raw, harness="codex").id != obs.id
    assert observe_hook(hook(tmp_path, session_id="other"), harness="claude-code").id != obs.id


def test_claude_findings_recovery_failure_and_unknown_evidence(tmp_path):
    root = shutil.copytree(EXAMPLE, tmp_path / "study")
    project = root / "kestrel.verify.json"
    (root / "citation.json").write_text('{"quote":"fabricated"}')
    raw = hook(root)
    obs, response = feedback_hook(raw, project, harness="claude-code")
    assert obs.audit.findings[0].status == "failed"
    assert "Check the source" in response["hookSpecificOutput"]["additionalContext"]
    assert set(response) == {"hookSpecificOutput"}  # No tool output replacement or blocking.
    assert json.loads(raw)["tool_response"] == {"original": "retained"}
    shutil.copy(EXAMPLE / "citation.json", root / "citation.json")
    obs, response = feedback_hook(raw, project, harness="claude-code")
    assert obs.audit.findings[0].status == "passed" and response == {}
    (root / "source.txt").unlink()
    obs, response = feedback_hook(raw, project, harness="claude-code")
    assert obs.audit.findings[0].status == "unverified"
    assert "unverified" in response["hookSpecificOutput"]["additionalContext"]
    for event in ("PostToolUseFailure", "PreToolUse", "Stop"):
        obs, response = feedback_hook(
            hook(root, hook_event_name=event), project, harness="claude-code"
        )
        assert obs.audit is None and response == {}
    obs, response = feedback_hook(raw, root / "missing.json", harness="claude-code")
    assert obs.monitor_outcome == "unavailable" and response


def test_hook_routing_and_codex_remote_filesystems(tmp_path, monkeypatch):
    root = shutil.copytree(EXAMPLE, tmp_path / "study")
    project = root / "kestrel.verify.json"
    obs, response = feedback_hook(
        hook(root, tool_input={"file_path": "unrelated"}), project, harness="claude-code"
    )
    assert obs.monitor_outcome == "no_matching_subject" and response == {}
    obs, response = feedback_hook(
        hook(root, tool_input={"file_path": "../outside"}), project, harness="claude-code"
    )
    assert obs.audit is None and response == {}
    obs, _ = feedback_hook(
        hook(root, tool_input={"file_path": project.name}), project, harness="claude-code"
    )
    assert len(obs.audit.findings) == 2
    with monkeypatch.context() as guard:
        guard.setattr(Path, "read_bytes", lambda path: pytest.fail(f"unexpected read: {path}"))
        for remote in (None, True, False):
            obs, response = feedback_hook(
                hook(root, tool_name="apply_patch", tool_target_is_remote=remote),
                project,
                harness="codex",
            )
            assert obs.monitor_outcome == "unavailable" and response
            assert obs.audit is None
    obs, response = feedback_hook(
        hook(tmp_path, tool_input={"file_path": str(root / "citation.json")}),
        project,
        harness="claude-code",
        require_project_cwd=True,
    )
    assert obs.audit is None and response == {}
    assert obs.kind == "tool_result"
    obs, response = feedback_hook(hook(root, tool_name="Bash"), project, harness="codex")
    assert obs.audit is None and response == {}


@pytest.mark.parametrize("raw", [b"{", b"[]", b"{}", b"x" * 1_048_577])
def test_hook_process_malformed_input_does_not_block_or_leak(tmp_path, raw):
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "kestrel.integrations.command_hooks",
            "--harness",
            "claude-code",
            "--project",
            str(tmp_path / "missing"),
        ],
        input=raw,
        capture_output=True,
        timeout=5,
    )
    assert result.returncode == 0 and result.stdout == b"{}\n" and not result.stderr


@pytest.mark.parametrize(
    "fields,failed",
    [
        ({"exitCode": 0}, False),
        ({"exitCode": 7}, True),
        ({"cancelled": True}, True),
        ({}, None),
    ],
)
def test_pi_saved_user_bash_status_and_partial_tail(tmp_path, fields, failed):
    path = tmp_path / "session.jsonl"
    path.write_text(
        json.dumps({"type": "session", "version": 3, "id": "session"})
        + "\n"
        + json.dumps(
            {
                "type": "message",
                "id": "shell",
                "parentId": None,
                "message": {"role": "bashExecution", **fields},
            }
        )
        + "\n{"
    )
    session = read_pi_session(path)
    assert session.ignored_partial_tail is True
    assert len(session.observations) == 1
    assert session.observations[0].kind == "user_bash"
    assert session.observations[0].failed is failed
    assert session.observations[0].usage is None


def pi_environment(tmp_path, actions, *, managed=False):
    agent_dir = tmp_path / "agent"
    agent_dir.mkdir()
    (agent_dir / "settings.json").write_text(
        json.dumps(
            {
                "extensions": [str(PROVIDER)] if managed else [str(PROVIDER), str(EXTENSION)],
                "defaultProvider": "kestrel-runtime-fixture",
                "defaultModel": "scripted",
                "quietStartup": True,
            }
        )
    )
    return {
        "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
        "HOME": str(tmp_path),
        "PI_CODING_AGENT_DIR": str(agent_dir),
        "PI_CODING_AGENT_SESSION_DIR": str(tmp_path / "sessions"),
        **({} if managed else {"KESTREL_PROJECT": "kestrel.verify.json"}),
        "KESTREL_SKIP_DOTENV": "1",
        "KESTREL_FIXTURE_ACTIONS": json.dumps(actions),
        "PYTHONPATH": str(ROOT / "src"),
    }


@pytest.mark.skipif(not os.environ.get("KESTREL_TEST_PI"), reason="requires Pi 1.8")
def test_pi_environment_loading_lifecycle_tools_and_feedback(tmp_path):
    root = shutil.copytree(EXAMPLE, tmp_path / "study")
    actions = [
        {"name": "write", "input": {"path": "@citation.json", "content": '{"quote":"fabricated"}'}},
        {
            "name": "edit",
            "input": {
                "path": "citation.json",
                "edits": [
                    {
                        "oldText": "fabricated",
                        "newText": "The analysis included 32 records after exclusions.",
                    }
                ],
            },
        },
        {"name": "bash", "input": {"command": "printf 'shell marker'; exit 7"}},
        {"name": "read", "input": {"path": "missing.txt"}},
        {"name": "write", "input": {"path": "unrelated.txt", "content": "unrelated"}},
    ]
    session = tmp_path / "session.jsonl"
    result = subprocess.run(
        [
            shutil.which("pi"),
            "--offline",
            "--mode",
            "json",
            "--session",
            str(session),
            "Run fixture.",
        ],
        cwd=root,
        env=pi_environment(tmp_path, actions),
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    source = [json.loads(line) for line in session.read_text().splitlines()]
    observed = read_pi_session(session)
    checks = [o for o in observed.observations if o.kind == "verification"]
    assert [o.monitor_outcome for o in checks] == ["checked", "checked", "no_matching_subject"]
    assert [o.audit.findings[0].status for o in checks[:2]] == ["failed", "passed"]
    results = [o for o in observed.observations if o.kind == "tool_result"]
    assert [o.failed for o in results] == [False, False, True, True, False]
    assert all(o.tool_result_id for o in checks)
    kinds = {o.kind for o in observed.observations}
    assert {"session_start", "session_shutdown", "agent_start", "agent_settled"} <= kinds
    first = next(e["message"] for e in source if e.get("message", {}).get("role") == "toolResult")
    assert "Successfully wrote" in first["content"][0]["text"]
    assert "Kestrel verification" in first["content"][1]["text"]


@pytest.mark.skipif(not os.environ.get("KESTREL_TEST_PI"), reason="requires Pi 1.8")
@pytest.mark.parametrize("approved", [False, True])
def test_installed_pi_default_discovery_feedback_and_export(tmp_path, approved):
    root = shutil.copytree(EXAMPLE, tmp_path / "study")
    actions = [
        {"name": "write", "input": {"path": "citation.json", "content": '{"quote":"invented"}'}},
        {
            "name": "edit",
            "input": {
                "path": "citation.json",
                "edits": [
                    {
                        "oldText": "invented",
                        "newText": "The analysis included 32 records after exclusions.",
                    }
                ],
            },
        },
    ]
    env = pi_environment(tmp_path, actions, managed=True)
    env.pop("PI_CODING_AGENT_SESSION_DIR")
    # The same acceptance check can exercise an installed wheel instead of the checkout.
    if installed_bin := os.environ.get("KESTREL_TEST_INSTALLED_BIN"):
        env.pop("PYTHONPATH")
        env["PATH"] = installed_bin + os.pathsep + os.environ["PATH"]
    settings = Path(env["PI_CODING_AGENT_DIR"]) / "settings.json"
    before = settings.read_bytes()

    def run(*args, code=0):
        result = subprocess.run(args, cwd=root, env=env, text=True, capture_output=True, timeout=30)
        assert result.returncode == code, (result.stdout, result.stderr)
        return result.stdout

    run("kestrel", "init")
    target = settings.parent / "extensions" / "futurehouse-kestrel.ts"
    assert not target.exists()
    run("kestrel", "init", "--apply", *(["--project"] if approved else []))
    assert target.is_file()
    run("kestrel", "usage", code=2)
    output = run("pi", "--offline", "--mode", "json", "Write and correct a synthetic quotation.")
    findings = json.loads(run("kestrel", "findings", "--json"))
    if approved:
        assert [f["status"] for f in findings] == ["failed", "passed"]
        assert "Kestrel verification (advisory)" in output
    else:
        assert findings == []
        assert "Kestrel verification (advisory)" not in output
    usage = json.loads(run("kestrel", "usage", "--json"))
    assert usage["sessions"] == 1
    assert usage["records"]
    out = root / ".kestrel" / "export"
    run("kestrel", "report", "--out", str(out), "--private")
    assert (out / "methods.md").is_file()
    report = json.loads((out / "research.json").read_text())
    assert report["findings"] == findings
    run("kestrel", "report", "--out", str(out), code=2)
    assert json.loads((out / "research.json").read_text()) == report
    run("kestrel", "uninstall", "--apply")
    assert not target.exists()
    assert settings.read_bytes() == before


@pytest.mark.skipif(not os.environ.get("KESTREL_TEST_PI"), reason="requires Pi 1.8")
def test_pi_manifest_changes_refresh_routing_and_audit_all_subjects(tmp_path):
    root = shutil.copytree(EXAMPLE, tmp_path / "study")
    manifest = json.loads((root / "kestrel.verify.json").read_text())
    manifest["subjects"][0]["evidence"]["citation"] = "new.json"
    actions = [
        {"name": "write", "input": {"path": "unrelated", "content": "unrelated"}},
        {
            "name": "write",
            "input": {"path": "kestrel.verify.json", "content": json.dumps(manifest)},
        },
        {"name": "write", "input": {"path": "citation.json", "content": '{"quote":"old"}'}},
        {"name": "write", "input": {"path": "new.json", "content": '{"quote":"fabricated"}'}},
    ]
    session = tmp_path / "session.jsonl"
    result = subprocess.run(
        [
            shutil.which("pi"),
            "--offline",
            "--mode",
            "json",
            "--session",
            str(session),
            "Run fixture.",
        ],
        cwd=root,
        env=pi_environment(tmp_path, actions),
        text=True,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    checks = [o for o in read_pi_session(session).observations if o.kind == "verification"]
    assert [o.monitor_outcome for o in checks] == [
        "no_matching_subject",
        "checked",
        "no_matching_subject",
        "checked",
    ]
    assert checks[1].audit.changed_path is None
    assert [f.status for f in checks[1].audit.findings] == ["unverified", "passed"]
    assert checks[3].audit.findings[0].status == "failed"
    assert checks[3].audit.findings[0].evidence["citation"].path == "new.json"


@pytest.mark.skipif(not os.environ.get("KESTREL_TEST_PI"), reason="requires Pi 1.8")
def test_pi_unavailable_audit_preserves_write_and_manual_verification(tmp_path):
    root = shutil.copytree(EXAMPLE, tmp_path / "study")
    actions = [{"name": "write", "input": {"path": "citation.json", "content": "artifact"}}]
    env = pi_environment(tmp_path, actions)
    env["KESTREL_PROJECT"] = "missing.json"
    session = tmp_path / "session.jsonl"
    command = [shutil.which("pi"), "--offline", "--mode", "json", "--session", str(session)]
    result = subprocess.run(
        [*command, "Run fixture."], cwd=root, env=env, text=True, capture_output=True, timeout=15
    )
    assert result.returncode == 0, result.stderr
    observations = read_pi_session(session).observations
    assert (root / "citation.json").read_text() == "artifact"
    assert next(o for o in observations if o.kind == "tool_result").failed is False
    assert (
        next(o for o in observations if o.kind == "verification").monitor_outcome == "unavailable"
    )
    assert "Kestrel audit unavailable" in session.read_text()
    env["KESTREL_PROJECT"] = "kestrel.verify.json"
    assistant_count = sum(o.kind == "assistant" for o in observations)
    result = subprocess.run(
        [*command, "/kestrel-verify"], cwd=root, env=env, text=True, capture_output=True, timeout=15
    )
    assert result.returncode == 0, result.stderr
    observations = read_pi_session(session).observations
    assert any(o.audit and len(o.audit.findings) == 2 for o in observations)
    assert any(o.kind == "feedback" and o.origin == "kestrel_reported" for o in observations)
    assert sum(o.kind == "assistant" for o in observations) == assistant_count


@pytest.mark.skipif(not os.environ.get("KESTREL_TEST_PI"), reason="requires Pi 1.8")
def test_pi_rpc_cancellation_keeps_failed_result_and_settled_state(tmp_path):
    root = shutil.copytree(EXAMPLE, tmp_path / "study")
    env = pi_environment(tmp_path, [{"name": "bash", "input": {"command": "sleep 10"}}])
    session = tmp_path / "cancelled.jsonl"
    process = subprocess.Popen(
        [
            shutil.which("pi"),
            "--offline",
            "--mode",
            "rpc",
            "--session",
            str(session),
        ],
        cwd=root,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    events = queue.Queue()

    def receive():
        for line in process.stdout:
            events.put(json.loads(line))

    threading.Thread(target=receive, daemon=True).start()
    try:
        process.stdin.write(json.dumps({"type": "prompt", "message": "Run fixture."}) + "\n")
        process.stdin.flush()
        while events.get(timeout=15).get("type") != "tool_execution_start":
            pass
        process.stdin.write('{"id":"abort","type":"abort"}\n')
        process.stdin.flush()
        while events.get(timeout=15).get("type") != "agent_end":
            pass
        process.stdin.write('{"id":"state","type":"get_state"}\n')
        process.stdin.flush()
        while True:
            event = events.get(timeout=15)
            if event.get("id") == "state":
                break
        observations = read_pi_session(session).observations
        assert next(o for o in observations if o.kind == "tool_result").failed is True
        assert next(o for o in observations if o.kind == "agent_settled").failed is True
        assert not any(o.audit for o in observations)
    finally:
        import signal

        os.killpg(process.pid, signal.SIGTERM)
        process.communicate(timeout=10)


@pytest.mark.skipif(
    not os.environ.get("KESTREL_TEST_PI_ACP"), reason="requires installed pi-acp and Pi 1.8"
)
def test_pi_acp_client_path_not_zed_ui(tmp_path):
    root = shutil.copytree(EXAMPLE, tmp_path / "study")
    env = pi_environment(
        tmp_path,
        [
            {
                "name": "write",
                "input": {
                    "path": "citation.json",
                    "content": '{"quote":"fabricated"}',
                },
            }
        ],
        managed=True,
    )
    subprocess.run(
        ["kestrel", "init", "--apply", "--project"],
        cwd=root,
        env=env,
        capture_output=True,
        check=True,
        timeout=15,
    )
    process = subprocess.Popen(
        [shutil.which("pi-acp")],
        cwd=root,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    messages = queue.Queue()

    def receive():
        for line in process.stdout:
            messages.put(json.loads(line))

    threading.Thread(target=receive, daemon=True).start()
    notifications = []

    def request(number, method, params):
        process.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": number, "method": method, "params": params}) + "\n"
        )
        process.stdin.flush()
        while True:
            message = messages.get(timeout=30)
            if message.get("id") == number:
                assert "error" not in message, message
                return message["result"]
            notifications.append(message)

    try:
        request(1, "initialize", {"protocolVersion": 1, "clientCapabilities": {}})
        session = request(2, "session/new", {"cwd": str(root), "mcpServers": []})
        result = request(
            3,
            "session/prompt",
            {
                "sessionId": session["sessionId"],
                "prompt": [{"type": "text", "text": "Run fixture."}],
            },
        )
        assert result["stopReason"] == "end_turn"
        assert "Kestrel verification" in json.dumps(notifications)
        paths = list((tmp_path / "sessions").rglob("*.jsonl"))
        assert len(paths) == 1
        observations = read_pi_session(paths[0]).observations
        assert any(o.audit and o.audit.findings[0].status == "failed" for o in observations)
        assert any(o.kind == "agent_settled" for o in observations)
    finally:
        # Terminate the complete isolated adapter/Pi process group on failure too.
        import signal

        os.killpg(process.pid, signal.SIGTERM)
        process.communicate(timeout=10)


@pytest.mark.skipif(not os.environ.get("KESTREL_TEST_CLAUDE"), reason="requires Claude Code")
def test_claude_process_with_local_scripted_anthropic_endpoint(tmp_path):
    root = shutil.copytree(EXAMPLE, tmp_path / "study")
    citation = root / "citation.json"
    corrected = citation.read_text()
    citation.unlink()
    requests = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            if len(requests) > 10:
                self.send_error(500, "offline fixture request limit")
                return
            feedback = "Check the source version" in json.dumps(body)
            first_write = not citation.exists()
            repair = not first_write and citation.read_text() != corrected and feedback
            write = (first_write or repair) and any(
                t.get("name") == "Write" for t in body.get("tools", [])
            )
            block = (
                {
                    "type": "tool_use",
                    "id": f"offline-write-{len(requests)}",
                    "name": "Write",
                    "input": {},
                }
                if write
                else {"type": "text", "text": ""}
            )
            message = {
                "id": f"msg_offline_{len(requests)}",
                "type": "message",
                "role": "assistant",
                "model": body.get("model", "claude-sonnet-4-5"),
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {
                    "input_tokens": 5,
                    "output_tokens": 1,
                    "cache_read_input_tokens": 3,
                    "cache_creation_input_tokens": 2,
                },
            }
            delta = (
                {
                    "type": "input_json_delta",
                    "partial_json": json.dumps(
                        {
                            "file_path": str(citation),
                            "content": corrected if repair else '{"quote":"fabricated"}',
                        }
                    ),
                }
                if write
                else {"type": "text_delta", "text": "Offline fixture complete."}
            )
            events = [
                {"type": "message_start", "message": message},
                {"type": "content_block_start", "index": 0, "content_block": block},
                {"type": "content_block_delta", "index": 0, "delta": delta},
                {"type": "content_block_stop", "index": 0},
                {
                    "type": "message_delta",
                    "delta": {
                        "stop_reason": "tool_use" if write else "end_turn",
                        "stop_sequence": None,
                    },
                    "usage": {"output_tokens": 1},
                },
                {"type": "message_stop"},
            ]
            output = "".join(
                f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("request-id", f"req_offline_{len(requests)}")
            self.send_header("Content-Length", str(len(output)))
            self.end_headers()
            self.wfile.write(output)

    executable = shutil.which("kestrel")
    assert executable, "Install the Kestrel wheel and place its executable on PATH."
    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "CLAUDE_CONFIG_DIR": str(tmp_path / "claude-config"),
        "KESTREL_SKIP_DOTENV": "1",
        "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}",
        "ANTHROPIC_API_KEY": "offline-fixture",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1",
    }
    try:
        subprocess.run(
            [executable, "init", "--agent", "claude-code", "--project", "--apply"],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )

        def claude(*arguments):
            result = subprocess.run(
                [
                    shutil.which("claude"),
                    "-p",
                    "Run offline fixture.",
                    "--model",
                    "claude-sonnet-4-5",
                    "--tools",
                    "Write",
                    "--allowedTools=Write",
                    "--output-format",
                    "json",
                    "--strict-mcp-config",
                    *arguments,
                ],
                cwd=root,
                env=env,
                text=True,
                capture_output=True,
                timeout=35,
            )
            assert result.returncode == 0, result.stderr or result.stdout
            return json.loads(result.stdout)["session_id"]

        session = claude()
        assert 3 <= len(requests) <= 6
        assert citation.read_text() == corrected
        assert "Kestrel verification (advisory)" in json.dumps(requests[1:])
        assert "Check the source version" in json.dumps(requests[1:])
        assert all(
            f.status == "passed"
            for f in audit(
                Project.model_validate_json((root / "kestrel.verify.json").read_bytes()),
                root,
                BUILTINS,
            ).findings
        )
        assert claude("--resume", session) == session
        fork = claude("--resume", session, "--fork-session")
        assert fork != session
        base = tmp_path / "claude-config"
        [original] = base.glob(f"projects/*/{session}.jsonl")
        [forked] = base.glob(f"projects/*/{fork}.jsonl")
        alias = tmp_path / "copy.jsonl"
        shutil.copyfile(original, alias)

        def kestrel(*args):
            return subprocess.run(
                [executable, *map(str, args)],
                cwd=root,
                env=env,
                text=True,
                capture_output=True,
                timeout=10,
            )

        rejected = kestrel("usage", "--claude")
        assert rejected.returncode != 0 and "share native records" in rejected.stderr
        for paths, count in (([original, alias], 4), ([forked], 5)):
            result = kestrel("usage", "--claude", "--json", *paths)
            assert result.returncode == 0, result.stderr
            usage = json.loads(result.stdout)
            assert usage["sessions"] == 1 and usage["totals"]["assistant_messages"] == count
            assert usage["totals"]["tokens"]["total"] == 11 * count
            assert usage["totals"]["tool_results"] == 2 and usage["totals"]["costs"] == []
        findings = kestrel("findings", "--claude", "--json")
        assert findings.returncode == 0 and json.loads(findings.stdout) == []
        out = tmp_path / "report"
        export = kestrel("report", "--claude", "--private", "--out", out)
        assert export.returncode == 0, export.stderr
        saved = (out / "research.json").read_text()
        assert "fabricated" not in saved and "Check the source version" not in saved
        record = json.loads(saved)
        assert len(record["sources"]) == 2 and record["findings"] == []
        record.pop("artifacts")
        assert reproduce_research_record(record) == record
    finally:
        server.shutdown()
        server.server_close()


def codex_rpc(codex, root, env, method, params):
    with subprocess.Popen(
        [codex, "app-server"],
        cwd=root,
        env=env,
        text=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as process:
        received = queue.Queue()

        def read_replies():
            for line in process.stdout:
                received.put(line)
            received.put(None)

        reader = threading.Thread(target=read_replies, daemon=True)
        reader.start()
        try:
            for message in (
                {
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "clientInfo": {"name": "fixture", "version": "1"},
                        "capabilities": {"experimentalApi": True},
                    },
                },
                {"method": "initialized"},
                {"id": 2, "method": method, "params": params},
            ):
                process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()
            while True:
                line = received.get(timeout=15)
                assert line is not None, "Codex app-server exited before replying"
                reply = json.loads(line)
                if reply.get("id") == 2:
                    assert "result" in reply, reply
                    return reply["result"]
        finally:
            process.terminate()
            reader.join(timeout=5)


class CodexLocalityUnavailable(Exception):
    """The native patch completed, but the hook cannot establish a local target."""


@pytest.mark.skipif(not os.environ.get("KESTREL_TEST_CODEX_BIN"), reason="requires Codex 0.174.0")
@pytest.mark.parametrize(
    "recovery",
    [
        pytest.param(False, id="transport-and-saved-usage"),
        pytest.param(
            True,
            id="audit-and-recovery",
            marks=pytest.mark.xfail(
                strict=True,
                raises=CodexLocalityUnavailable,
                reason="Codex 0.174.0 PostToolUse does not identify the patch target filesystem",
            ),
        ),
    ],
)
def test_codex_native_patch_and_bash_hook_delivery(tmp_path, recovery):
    codex = os.environ["KESTREL_TEST_CODEX_BIN"]
    assert subprocess.check_output([codex, "--version"], text=True).strip() == "codex-cli 0.174.0"
    root = shutil.copytree(EXAMPLE, tmp_path / "study")
    citation = root / "citation.json"
    corrected = citation.read_text().strip()
    citation.unlink()
    home = tmp_path / "codex"
    home.mkdir()
    requests = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            if len(requests) > 4:
                self.send_error(500, "offline fixture request limit")
                return
            step = len(requests)
            if step == 1:
                item = {
                    "type": "custom_tool_call",
                    "call_id": "offline-patch",
                    "name": "apply_patch",
                    "input": "*** Begin Patch\n*** Add File: citation.json\n"
                    '+{"quote":"fabricated"}\n*** End Patch',
                }
            elif step == 2 and recovery and "Check the source version" in json.dumps(body):
                item = {
                    "type": "custom_tool_call",
                    "call_id": "offline-correction",
                    "name": "apply_patch",
                    "input": "*** Begin Patch\n*** Update File: citation.json\n@@\n"
                    '-{"quote":"fabricated"}\n'
                    f"+{corrected}\n*** End Patch",
                }
            elif step == 2:
                item = {
                    "type": "function_call",
                    "call_id": "offline-shell",
                    "name": "exec_command",
                    "arguments": json.dumps({"cmd": "printf 'offline shell control'"}),
                }
            else:
                item = {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "Offline fixture complete."}],
                }
            response_id = f"resp_offline_{step}"
            events = [
                {"type": "response.created", "response": {"id": response_id}},
                {"type": "response.output_item.done", "item": item},
                {
                    "type": "response.completed",
                    "response": {
                        "id": response_id,
                        "usage": {
                            "input_tokens": step,
                            "output_tokens": 1,
                            "total_tokens": step + 1,
                        },
                    },
                },
            ]
            output = "".join(
                f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(output)))
            self.end_headers()
            self.wfile.write(output)

    command = shlex.join(
        [
            sys.executable,
            "-m",
            "kestrel.integrations.command_hooks",
            "--harness",
            "codex",
            "--project",
            str(root / "kestrel.verify.json"),
        ]
    )
    captures = {name: tmp_path / f"{name}.json" for name in ("apply_patch", "Bash")}
    config_dir = root / ".codex"
    config_dir.mkdir()
    hook_file = config_dir / "hooks.json"
    hook_file.write_text(
        json.dumps(
            {
                "hooks": {
                    "PostToolUse": [
                        {
                            "matcher": f"^{name}$",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": f"tee {shlex.quote(str(capture))} | {command}",
                                }
                            ],
                        }
                        for name, capture in captures.items()
                    ]
                }
            }
        )
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    config = home / "config.toml"
    provider_config = (
        'model_provider = "offline"\nmodel = "gpt-5.5"\n'
        "[features]\nhooks = true\n"
        '[model_providers.offline]\nname = "Offline fixture"\n'
        f'base_url = "http://127.0.0.1:{server.server_port}/v1"\n'
        'wire_api = "responses"\nrequires_openai_auth = false\nrequest_max_retries = 0\n'
    )
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "CODEX_HOME": str(home),
        "KESTREL_SKIP_DOTENV": "1",
    }
    try:
        linked = tmp_path / "linked"
        for git_args in (
            ["init"],
            [
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "commit",
                "--allow-empty",
                "-m",
                "fixture",
            ],
            ["worktree", "add", "--detach", str(linked)],
        ):
            subprocess.run(["git", *git_args], cwd=root, env=env, check=True, capture_output=True)
        config.write_text(provider_config)
        params = {"cwds": [str(root.resolve()), str(linked.resolve())]}
        data = codex_rpc(codex, root, env, "hooks/list", params)["data"]
        assert all(not entry["hooks"] for entry in data)
        config.write_text(
            provider_config + f"\n[projects.{json.dumps(str(root.resolve()))}]\n"
            'trust_level = "trusted"\n'
        )
        data = codex_rpc(codex, root, env, "hooks/list", params)["data"]
        assert [len(entry["hooks"]) for entry in data] == [2, 0]
        (linked / ".codex").mkdir()
        linked_hooks = linked / ".codex" / "hooks.json"
        linked_hooks.write_text(hook_file.read_text().replace("tee ", "echo linked; tee "))
        data = codex_rpc(codex, root, env, "hooks/list", params)["data"]
        assert [len(entry["hooks"]) for entry in data] == [2, 2]
        for entry in data:
            assert {h["sourcePath"] for h in entry["hooks"]} == {str(hook_file.resolve())}
            assert {h["trustStatus"] for h in entry["hooks"]} == {"untrusted"}
        # Seed only the disposable home with Codex's persisted per-hook approval,
        # using the exact keys and hashes returned by discovery. No bypass flags.
        with config.open("a") as stream:
            for hook_metadata in data[0]["hooks"]:
                stream.write(
                    f"\n[hooks.state.{json.dumps(hook_metadata['key'])}]\n"
                    f"trusted_hash = {json.dumps(hook_metadata['currentHash'])}\n"
                )
        trusted = codex_rpc(codex, root, env, "hooks/list", params)["data"]
        assert {h["trustStatus"] for h in trusted[0]["hooks"]} == {"trusted"}

        def execute(*arguments):
            result = subprocess.run(
                [codex, "exec", "--sandbox", "workspace-write", "--json", *arguments],
                cwd=root,
                env=env,
                text=True,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=30,
            )
            assert result.returncode == 0, result.stderr or result.stdout
            return [json.loads(line) for line in result.stdout.splitlines()]

        events = execute("Run offline fixture.")
        assert len(requests) == 3
        assert any(
            t.get("type") == "custom" and t.get("name") == "apply_patch"
            for t in requests[0]["tools"]
        )
        followup = json.dumps(requests[1])
        assert "Success. Updated the following files" in followup
        if recovery:
            if "Codex did not establish a local patch target" in followup:
                assert citation.read_text().strip() == '{"quote":"fabricated"}'
                raise CodexLocalityUnavailable
            assert "Kestrel verification (advisory)" in followup
            assert "Check the source version" in followup
            assert citation.read_text().strip() == corrected
            project = Project.model_validate_json((root / "kestrel.verify.json").read_bytes())
            findings = audit(project, root, BUILTINS).findings
            assert findings and all(f.status == "passed" for f in findings)
            return
        assert json.loads(citation.read_text()) == {"quote": "fabricated"}
        patch = json.loads(captures["apply_patch"].read_text())
        shell = json.loads(captures["Bash"].read_text())
        assert patch["tool_use_id"] == "offline-patch" and patch["tool_name"] == "apply_patch"
        assert "tool_target_is_remote" not in patch
        assert patch["cwd"] == str(root.resolve())
        assert shell["tool_name"] == "Bash" and "offline shell control" in shell["tool_response"]
        assert "Kestrel audit unavailable: Codex did not establish a local patch target" in followup
        assert "Check the source version" not in json.dumps(requests[1:])
        assert "offline shell control" in json.dumps(requests[2])
        session = next(e["thread_id"] for e in events if e["type"] == "thread.started")
        execute("resume", session, "Resume the offline fixture.")
        fork = codex_rpc(
            codex, root, env, "thread/fork", {"threadId": session, "excludeTurns": True}
        )
        assert fork["thread"]["id"] != session
        rollout = Path(patch["transcript_path"])
        forked = next((home / "sessions").rglob(f"*{fork['thread']['id']}.jsonl"))
        archived = home / "archived_sessions" / rollout.name
        archived.parent.mkdir()
        shutil.copyfile(rollout, archived)
        executable = shutil.which("kestrel")
        assert executable, "Install the Kestrel wheel and place its executable on PATH."

        def kestrel(*arguments):
            return subprocess.run(
                [executable, *map(str, arguments)],
                cwd=root,
                env=env,
                text=True,
                capture_output=True,
                timeout=10,
            )

        usage = kestrel("usage", "--codex", "--json", rollout, archived)
        assert usage.returncode == 0, usage.stderr
        report = json.loads(usage.stdout)
        assert report["sessions"] == 1 and report["collapsed_observations"] == 8
        assert report["totals"]["tokens"]["total"] == 14
        assert report["totals"]["costs"] == [] and report["totals"]["messages_without_cost"] == 4
        assert report["totals"]["tool_results"] == 2 and report["totals"]["tool_failures"] == 0
        unsafe = kestrel("usage", "--codex", rollout, forked)
        assert unsafe.returncode != 0 and "double-counting" in unsafe.stderr
        assert read_codex_session(forked).has_parent_session
        assert not read_codex_session(forked).observations  # Parent history is external.

        destination = tmp_path / "export"
        export = kestrel(
            "report", "--codex", "--private", "--out", destination, rollout, archived, forked
        )
        assert export.returncode == 0, export.stderr
        saved = (destination / "research.json").read_text()
        assert "fabricated" not in saved and "Kestrel audit unavailable" not in saved
        record = json.loads(saved)
        record.pop("artifacts")
        assert len(record["sources"]) == 2 and not record["findings"]
        assert reproduce_research_record(record) == record
        native = read_codex_session(rollout)
        for obs in record["observations"]:
            line = json.loads(read_record_bytes(native, obs["ref"]))
            if obs["usage"] is not None:
                assert line["type"] == "token_usage_record"
                assert line["payload"]["usage"]["total_tokens"] == obs["usage"]["tokens"]["total"]
    finally:
        server.shutdown()
        server.server_close()
