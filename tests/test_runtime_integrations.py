"""Adapter contracts; real-process tests use offline providers, never paid APIs."""

import hashlib
import json
import os
import queue
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from kestrel.integrations.claude_session import read_claude_session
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
    assert obs.audit.findings[0].status == "failed" and response == {}
    obs, response = feedback_hook(raw, project, harness="claude-code", advisory=True)
    assert "Check the source" in response["hookSpecificOutput"]["additionalContext"]
    assert set(response) == {"hookSpecificOutput"}  # No tool output replacement or blocking.
    assert json.loads(raw)["tool_response"] == {"original": "retained"}
    shutil.copy(EXAMPLE / "citation.json", root / "citation.json")
    obs, response = feedback_hook(raw, project, harness="claude-code")
    assert obs.audit.findings[0].status == "passed" and response == {}
    (root / "source.txt").unlink()
    obs, response = feedback_hook(raw, project, harness="claude-code", advisory=True)
    assert obs.audit.findings[0].status == "unverified"
    assert "unverified" in response["hookSpecificOutput"]["additionalContext"]
    for event in ("PostToolUseFailure", "PreToolUse", "Stop"):
        obs, response = feedback_hook(
            hook(root, hook_event_name=event), project, harness="claude-code"
        )
        assert obs.audit is None and response == {}
    obs, response = feedback_hook(raw, root / "missing.json", harness="claude-code")
    assert obs.monitor_outcome == "unavailable" and response == {}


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
    (root / "redirected").symlink_to(tmp_path / "outside")
    with monkeypatch.context() as guard:
        guard.setattr(Path, "read_bytes", lambda path: pytest.fail(f"unexpected read: {path}"))
        for harness, event in (
            ("claude-code", {"tool_input": {"file_path": "redirected"}}),
            (
                "gemini",
                {
                    "hook_event_name": "AfterTool",
                    "tool_name": "write_file",
                    "tool_response": {"returnDisplay": {"filePath": str(root / "different")}},
                },
            ),
            ("opencode", {"tool_name": "write", "completed_path": str(root / "different")}),
        ):
            obs, response = feedback_hook(hook(root, **event), project, harness=harness)
            assert obs.kind == "tool_result" and obs.audit is None and response == {}
        for remote in (None, True, False):
            obs, response = feedback_hook(
                hook(root, tool_name="apply_patch", tool_target_is_remote=remote),
                project,
                harness="codex",
            )
            assert obs.monitor_outcome == "unavailable" and response == {}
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


def test_codex_requires_completed_local_target_before_reading_evidence(tmp_path, monkeypatch):
    root = shutil.copytree(EXAMPLE, tmp_path / "study").resolve()
    project = root / "kestrel.verify.json"
    citation = root / "citation.json"
    citation.write_text('{"quote":"fabricated"}')
    home = tmp_path.resolve() / "codex"
    monkeypatch.setenv("CODEX_HOME", str(home))
    rollout = home / "sessions" / "rollout-fixture.jsonl"
    rollout.parent.mkdir(parents=True)
    header = {"id": "session-a", "session_id": "session-a", "history_mode": "paginated"}
    completion = {
        "id": "tool-a",
        "type": "FileChange",
        "status": "completed",
        "stdout": "Success. Updated the following files:\nA citation.json\n",
        "stderr": "",
    }

    def record(*targets, version="0.176.0-alpha.11", **item):
        rollout.write_text(
            json.dumps({"type": "session_meta", "payload": {**header, "cli_version": version}})
            + "\n"
            + json.dumps(
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "item_completed",
                        "thread_id": "session-a",
                        "turn_id": "turn-a",
                        "item": {
                            **completion,
                            "changes": {str(p): {"type": "add"} for p in targets},
                            **item,
                        },
                    },
                }
            )
            + "\n"
        )

    event = {
        "tool_name": "apply_patch",
        "tool_target_is_remote": False,
        "turn_id": "turn-a",
        "transcript_path": str(rollout),
        "tool_input": {
            "command": "*** Begin Patch\n*** Add File: citation.json\n+x\n*** End Patch"
        },
        "tool_response": "Exit code: 0\nWall time: 0 seconds\nOutput:\n" + completion["stdout"],
    }
    path_open = Path.open

    def guard_evidence(path, *args, **kwargs):
        assert not path.is_relative_to(root), f"unexpected project read: {path}"
        return path_open(path, *args, **kwargs)

    with monkeypatch.context() as guard:
        guard.setattr(Path, "open", guard_evidence)
        for targets, changes, overrides in (
            ((citation,), {}, {"tool_target_is_remote": True}),
            ((citation,), {}, {"tool_target_is_remote": None}),
            ((citation,), {}, {"tool_target_is_remote": 0}),
            ((citation,), {"version": "0.174.0"}, {}),
            ((citation,), {"status": "failed"}, {}),
            ((citation,), {"id": "another-call"}, {}),
            ((citation,), {}, {"turn_id": "another-turn"}),
            ((citation,), {}, {"tool_response": "Exit code: 1"}),
            ((citation,), {}, {"parent_tool_use_id": "shell"}),
            ((citation,), {}, {"cwd": str(root.parent)}),
            ((citation,), {"changes": {str(citation): []}}, {}),
            ((root / "different.json",), {}, {}),
            ((root.parent / "citation.json",), {}, {}),
            ((citation, root / "second.json"), {}, {}),
        ):
            record(*targets, **changes)
            obs, response = feedback_hook(
                hook(root, **{**event, **overrides}), project, harness="codex"
            )
            assert obs.audit is None and obs.monitor_outcome == "unavailable" and response == {}
        record(citation)
        last = rollout.read_bytes().splitlines(keepends=True)[-1]
        with rollout.open("ab") as stream:
            stream.write(last)
        obs, _ = feedback_hook(hook(root, **event), project, harness="codex")
        assert obs.audit is None and obs.monitor_outcome == "unavailable"
        citation.unlink()
        citation.symlink_to(root.parent / "citation.json")
        record(citation)
        obs, _ = feedback_hook(hook(root, **event), project, harness="codex")
        assert obs.audit is None and obs.monitor_outcome == "unavailable"
    citation.unlink()
    citation.write_text('{"quote":"fabricated"}')
    raw = hook(root, **event)
    obs, response = feedback_hook(raw, project, harness="codex")
    assert obs.audit.findings[0].status == "failed" and response == {}
    _, response = feedback_hook(raw, project, harness="codex", advisory=True)
    assert "Check the source" in response["hookSpecificOutput"]["additionalContext"]
    saved = read_codex_session(rollout).observations
    assert [o.kind for o in saved] == ["tool_result", "verification"]
    assert saved[-1].audit == obs.audit
    shutil.copyfile(EXAMPLE / "citation.json", citation)
    with monkeypatch.context() as guard:
        guard.setattr(Path, "open", guard_evidence)
        replay, _ = feedback_hook(raw, project, harness="codex")
    assert replay.audit == obs.audit
    assert read_codex_session(rollout).observations == saved


@pytest.mark.parametrize(
    "raw", [b"{", b"[]", b"{}", b"x" * 1_048_577],
    ids=["truncated-json", "array", "missing-fields", "over-limit"],
)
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
        "PI_OFFLINE": "1",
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
        env={**pi_environment(tmp_path, actions), "KESTREL_ADVISORY": "1"},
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
def test_installed_pi_default_discovery_and_export(tmp_path, approved):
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
    assert findings == []
    assert "Kestrel verification (advisory)" not in output
    [session] = (settings.parent / "sessions").rglob("*.jsonl")
    kinds = {o.kind for o in read_pi_session(session).observations}
    assert ("session_start" in kinds) is approved
    assert "verification" not in kinds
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
def test_pi_recording_preserves_provider_context(tmp_path, record_property):
    root = shutil.copytree(EXAMPLE, tmp_path / "study")
    artifact = root / "citation.json"
    original = artifact.read_text()
    actions = [
        {"name": "write", "input": {"path": artifact.name, "content": '{"quote":"wrong"}'}},
        {"name": "write", "input": {"path": artifact.name, "content": original}},
    ]
    env = pi_environment(tmp_path, actions, managed=True)
    baseline = None
    for mode in ("native", "lifecycle", "live_audit"):
        artifact.write_text(original)
        context = tmp_path / f"{mode}-context.jsonl"
        session = tmp_path / f"{mode}.jsonl"
        command = ["pi", "--offline"]
        if mode != "native":
            command += ["-e", str(EXTENSION), "--kestrel-project", "kestrel.verify.json"]
        if mode == "live_audit":
            command += ["--kestrel-live-audit"]
        start = time.perf_counter()
        result = subprocess.run(
            [*command, "--mode", "json", "--session", str(session), "Run controlled writes."],
            cwd=root,
            env={**env, "KESTREL_FIXTURE_CONTEXT": str(context)},
            capture_output=True,
            text=True,
            timeout=20,
        )
        record_property(f"{mode}_elapsed_seconds", time.perf_counter() - start)
        assert result.returncode == 0, result.stderr
        record_property(f"{mode}_session_bytes", session.stat().st_size)
        assert artifact.read_text() == original
        observations = read_pi_session(session).observations
        assert sum(o.kind == "tool_result" and o.failed is False for o in observations) == 2
        starts = [o.origin for o in observations if o.kind == "session_start"]
        assert starts == (["kestrel_reported"] if mode != "native" else [])
        findings = [o for o in observations if o.audit]
        assert [o.audit.findings[0].status for o in findings] == (
            ["failed", "passed"] if mode == "live_audit" else []
        )
        if findings:
            record_property(
                "live_audit_probe_seconds", sum(o.probe_elapsed_seconds for o in findings)
            )
        captured = [json.loads(line) for line in context.read_text().splitlines()]
        assert len(captured) == 3
        if mode == "native":
            baseline = captured
        else:
            assert captured == baseline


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
        env={**pi_environment(tmp_path, actions), "KESTREL_LIVE_AUDIT": "1"},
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
    env.update(KESTREL_PROJECT="missing.json", KESTREL_LIVE_AUDIT="1")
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
    assert "Kestrel audit unavailable" not in session.read_text()
    env["KESTREL_PROJECT"] = "kestrel.verify.json"
    assistant_count = sum(o.kind == "assistant" for o in observations)
    result = subprocess.run(
        [*command, "/kestrel-verify"], cwd=root, env=env, text=True, capture_output=True, timeout=15
    )
    assert result.returncode == 0, result.stderr
    observations = read_pi_session(session).observations
    assert any(o.audit and len(o.audit.findings) == 2 for o in observations)
    assert not any(o.kind == "feedback" for o in observations)  # No custom model message.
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
    assert subprocess.check_output(["pi", "--version"], text=True).strip() == "1.8.0"
    root = shutil.copytree(EXAMPLE, tmp_path / "study")
    citation = root / "citation.json"
    corrected = citation.read_text()
    outside = tmp_path / "outside.json"
    outside.write_text(corrected)
    env = pi_environment(
        tmp_path,
        [
            {
                "name": "write",
                "input": {"path": citation.name, "content": '{"quote":"fabricated"}'},
            },
            {"name": "write", "input": {"path": str(outside), "content": '{"quote":"outside"}'}},
            {"name": "write", "input": {"path": citation.name, "content": corrected}},
        ],
        managed=True,
    )
    settings = Path(env["PI_CODING_AGENT_DIR"]) / "settings.json"
    before = settings.read_bytes()
    extension = settings.parent / "extensions" / "futurehouse-kestrel.ts"

    def run(*args):
        result = subprocess.run(
            args, cwd=root, env=env, capture_output=True, text=True, check=True, timeout=30
        )
        return result.stdout

    run("kestrel", "init", "--project")
    assert not extension.exists()
    run("kestrel", "init", "--project", "--apply")
    # Exercise both launch paths with the exact same managed extension and approval.
    env["KESTREL_ADVISORY"] = "1"
    run("pi", "--offline", "--mode", "json", "Run CLI fixture.")
    sessions = Path(env["PI_CODING_AGENT_SESSION_DIR"])
    [cli_path] = sessions.rglob("*.jsonl")
    assert [
        o.audit.findings[0].status for o in read_pi_session(cli_path).observations if o.audit
    ] == ["failed", "passed"]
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
        [path] = set(sessions.rglob("*.jsonl")) - {cli_path}
        before_resume = read_pi_session(path).observations
        checks = [o for o in before_resume if o.kind == "verification"]
        assert [o.audit.findings[0].status for o in checks if o.audit] == ["failed", "passed"]
        assert citation.read_text() == corrected and outside.read_text() == '{"quote":"outside"}'
        source = [json.loads(line) for line in path.read_text().splitlines()]
        results = [e["message"] for e in source if e.get("message", {}).get("role") == "toolResult"]
        assert len(results) == 3 and all(not tool["isError"] for tool in results)
        assert all("Successfully wrote" in tool["content"][0]["text"] for tool in results)
        assert "Kestrel verification" in results[0]["content"][1]["text"]
        assert len(results[1]["content"]) == 1
        assert [o.tool_call_id for o in checks if o.audit] == [
            results[i]["toolCallId"] for i in (0, 2)
        ]
        assert any(o.kind == "agent_settled" for o in before_resume)

        request(
            4,
            "session/load",
            {"sessionId": session["sessionId"], "cwd": str(root), "mcpServers": []},
        )
        result = request(
            5,
            "session/prompt",
            {
                "sessionId": session["sessionId"],
                "prompt": [{"type": "text", "text": "Resume fixture."}],
            },
        )
        assert result["stopReason"] == "end_turn"
        resumed = read_pi_session(path).observations
        assert [o.id for o in resumed if o.audit] == [o.id for o in checks if o.audit]
        previous_ids = {o.id for o in before_resume}
        assert previous_ids < {o.id for o in resumed}
        assert {"user", "assistant"} <= {o.kind for o in resumed if o.id not in previous_ids}
        assert set(sessions.rglob("*.jsonl")) == {cli_path, path}
    finally:
        # Terminate the complete isolated adapter/Pi process group on failure too.
        import signal

        os.killpg(process.pid, signal.SIGTERM)
        process.communicate(timeout=10)
    run("kestrel", "uninstall", "--apply")
    assert not extension.exists() and settings.read_bytes() == before


@pytest.mark.parametrize("launch,advisory", [("cli", False), ("cli", True), ("acp", True)])
def test_claude_process_with_local_scripted_anthropic_endpoint(
    tmp_path, launch, advisory, acp_client
):
    if launch == "cli":
        if not os.environ.get("KESTREL_TEST_CLAUDE"):
            pytest.skip("requires Claude Code 2.1.321")
        backend = shutil.which("claude")
        expected = "2.1.321"
    else:
        adapter = os.environ.get("KESTREL_TEST_CLAUDE_ACP_BIN")
        backend = os.environ.get("KESTREL_TEST_CLAUDE_ACP_BACKEND")
        if not adapter or not backend:
            pytest.skip("requires Claude Agent ACP 0.114.0 and its Claude Code 2.1.333 backend")
        assert subprocess.check_output([adapter, "--version"], text=True).strip() == "0.114.0"
        expected = "2.1.333"
    assert subprocess.check_output([backend, "--version"], text=True).split()[0] == expected
    root = shutil.copytree(EXAMPLE, tmp_path / "study")
    citation = root / "citation.json"
    corrected = citation.read_text()
    citation.unlink()
    outside = tmp_path / "outside.json"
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
            rejected = not first_write and not outside.exists() and feedback
            repair = (
                not first_write and not rejected and citation.read_text() != corrected and feedback
            )
            write = (first_write or rejected or repair) and any(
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
                            "file_path": str(outside if rejected else citation),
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
            [executable, "init", "--agent", "claude-code", "--project", "--apply"]
            + (["--advisory"] if advisory else []),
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
                    backend,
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

        base = tmp_path / "claude-config"
        if launch == "acp":
            env["CLAUDE_CODE_EXECUTABLE"] = backend
            env["ANTHROPIC_MODEL"] = "claude-sonnet-4-5"

            def answer(message):
                assert message["method"] == "session/request_permission", message
                options = message["params"]["options"]
                option = next(o for o in options if o["kind"] == "allow_once")
                return {"outcome": {"outcome": "selected", "optionId": option["optionId"]}}

            with acp_client([adapter], cwd=root, env=env, answer=answer) as (request, _):
                request(1, "initialize", protocolVersion=1, clientCapabilities={})
                session = request(2, "session/new", cwd=str(root), mcpServers=[])["sessionId"]
                prompt = [{"type": "text", "text": "Run offline fixture."}]
                response = request(3, "session/prompt", sessionId=session, prompt=prompt)
                assert response["stopReason"] == "end_turn"
                assert citation.read_text() == corrected and outside.exists()
                assert "Check the source version" in json.dumps(requests)
                assert "kestrel.audit/v1" not in json.dumps(requests)
                assert "File created successfully" in json.dumps(requests)
                [transcript] = base.glob(f"projects/*/{session}.jsonl")
                before = read_claude_session(transcript).observations
                statuses = [o.audit.findings[0].status for o in before if o.audit]
                assert statuses == ["failed", "passed"]
                request(4, "session/load", sessionId=session, cwd=str(root), mcpServers=[])
                response = request(5, "session/prompt", sessionId=session, prompt=prompt)
                assert response["stopReason"] == "end_turn"
                after = read_claude_session(transcript).observations
                assert set(o.id for o in before) < set(o.id for o in after)
                assert [o.audit.findings[0].status for o in after if o.audit] == statuses
            return

        session = claude()
        if not advisory:
            assert citation.read_text() == '{"quote":"fabricated"}' and not outside.exists()
            assert len(requests) == 2
            followup = json.dumps(requests[1])
            for marker in ("Kestrel verification", "Check the source version", "kestrel.audit/v1"):
                assert marker not in followup
            assert "File created successfully" in followup
            [source] = base.glob(f"projects/*/{session}.jsonl")
            findings = [
                o.audit.findings[0].status
                for o in read_claude_session(source).observations
                if o.audit
            ]
            assert findings == ["failed"]
            return
        assert 3 <= len(requests) <= 6
        assert citation.read_text() == corrected and outside.exists()
        assert "Kestrel verification (advisory)" in json.dumps(requests[1:])
        assert "Check the source version" in json.dumps(requests[1:])
        assert "kestrel.audit/v1" not in json.dumps(requests)
        assert "File created successfully" in json.dumps(requests[1:])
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
        for paths, count in (([original, alias], 5), ([forked], 6)):
            result = kestrel("usage", "--claude", "--json", *paths)
            assert result.returncode == 0, result.stderr
            usage = json.loads(result.stdout)
            assert usage["sessions"] == 1 and usage["totals"]["assistant_messages"] == count
            assert usage["totals"]["tokens"]["total"] == 11 * count
            assert usage["totals"]["tool_results"] == 3 and usage["totals"]["costs"] == []
        findings = kestrel("findings", "--claude", "--json", original, alias)
        assert findings.returncode == 0, findings.stderr
        assert [f["status"] for f in json.loads(findings.stdout)] == ["failed", "passed"]
        out = tmp_path / "report"
        export = kestrel("report", "--claude", "--private", "--out", out)
        assert export.returncode == 0, export.stderr
        saved = (out / "research.json").read_text()
        assert "fabricated" not in saved
        record = json.loads(saved)
        assert len(record["sources"]) == 2
        assert sorted(f["status"] for f in record["findings"]) == [
            "failed",
            "failed",
            "passed",
            "passed",
        ]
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


@pytest.mark.parametrize("launch", ["cli", "acp"])
@pytest.mark.parametrize("alpha", [False, True], ids=["stable", "alpha"])
def test_codex_hook_delivery_and_saved_usage(tmp_path, launch, alpha, acp_client, monkeypatch):
    version = "0.176.0-alpha.11" if alpha else "0.174.0"
    codex = os.environ.get("KESTREL_TEST_CODEX_ALPHA_BIN" if alpha else "KESTREL_TEST_CODEX_BIN")
    if not codex:
        pytest.skip(f"requires Codex {version}")
    adapter = os.environ.get("KESTREL_TEST_CODEX_ACP_BIN")
    if launch == "acp":
        if not adapter:
            pytest.skip("requires Codex ACP 2.13.0")
        assert subprocess.check_output([adapter, "--version"], text=True).split()[-1] == "2.13.0"
    assert (
        subprocess.check_output([codex, "--version"], text=True).strip() == f"codex-cli {version}"
    )
    root = shutil.copytree(EXAMPLE, tmp_path / "study").resolve()
    citation = root / "citation.json"
    correct = citation.read_text().rstrip("\n")
    citation.unlink()
    if alpha:
        (root / "nested").mkdir()
    home = tmp_path.resolve() / "codex"
    home.mkdir()
    requests = []
    title_requests = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            # The alpha ACP launch also generates a title on a separate, tool-less request.
            title = alpha and launch == "acp" and not body.get("tools")
            (title_requests if title else requests).append(body)
            if len(requests) + len(title_requests) > (8 if launch == "acp" or alpha else 4):
                self.send_error(500, "offline fixture request limit")
                return
            step = len(requests)
            if title:
                item = {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "Offline fixture"}],
                }
            elif step == 1:
                item = {
                    "type": "custom_tool_call",
                    "call_id": "offline-patch",
                    "name": "apply_patch",
                    "input": "*** Begin Patch\n*** Add File: citation.json\n"
                    '+{"quote":"fabricated"}\n*** End Patch',
                }
            elif alpha and step in (2, 3):
                if step == 2 and "Check the source version" not in json.dumps(body):
                    self.send_error(500, "offline fixture did not receive the repair advisory")
                    return
                item = {
                    "type": "custom_tool_call",
                    "call_id": "offline-repair" if step == 2 else "offline-nested",
                    "name": "apply_patch",
                    "input": (
                        "*** Begin Patch\n*** Update File: citation.json\n@@\n"
                        '-{"quote":"fabricated"}\n'
                        f"+{correct}\n*** End Patch"
                        if step == 2
                        else "*** Begin Patch\n*** Add File: nested/citation.json\n"
                        "+x\n*** End Patch"
                    ),
                }
            elif step == (4 if alpha else 2):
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
            response_id = f"resp_title_{len(title_requests)}" if title else f"resp_offline_{step}"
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
            "--mode",
            "advisory",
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
                                    "command": (
                                        f"{{ tee -a {shlex.quote(str(capture))}; "
                                        f"printf '\\n' >> {shlex.quote(str(capture))}; }} "
                                        f"| {command}"
                                        if alpha
                                        else f"tee {shlex.quote(str(capture))} | {command}"
                                    ),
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

        def alpha_write_observations():
            patches = [
                json.loads(line) for line in captures["apply_patch"].read_bytes().splitlines()
            ]
            assert [p["tool_use_id"] for p in patches] == [
                "offline-patch",
                "offline-repair",
                "offline-nested",
            ]
            assert all(p["tool_target_is_remote"] is False for p in patches)
            assert citation.read_text() == correct + "\n"
            assert (root / "nested/citation.json").read_text() == "x\n"
            assert len(requests) == 5
            for idx, changed in enumerate(
                ("A citation.json", "M citation.json", "A nested/citation.json"), 1
            ):
                assert "Success. Updated the following files:\\n" + changed in json.dumps(
                    requests[idx]
                )
            assert "Check the source version" in json.dumps(requests[1])
            assert "Kestrel audit unavailable" not in json.dumps(requests[2])
            assert (
                "Kestrel audit unavailable: Codex did not establish a local patch target"
                in json.dumps(requests[3])
            )
            assert "offline shell control" in json.dumps(requests[4])

            # Revisit the authentic out-of-scope delivery with project reads prohibited.
            with monkeypatch.context() as guard:
                guard.setenv("CODEX_HOME", str(home))
                guard.setattr(
                    Path, "open", lambda path, *a, **kw: pytest.fail(f"unexpected read: {path}")
                )
                obs, _ = feedback_hook(
                    json.dumps(patches[-1]).encode(), root / "kestrel.verify.json", harness="codex"
                )
                assert obs.audit is None

            rollout = Path(patches[0]["transcript_path"])
            before = read_codex_session(rollout).observations
            findings = [o for o in before if o.audit is not None]
            assert [(o.tool_call_id, [f.status for f in o.audit.findings]) for o in findings] == [
                ("offline-patch", ["failed"]),
                ("offline-repair", ["passed"]),
            ]
            assert len(list(rollout.with_suffix(".kestrel").glob("*.json"))) == 2
            return rollout, before

        def assert_alpha_resume(rollout, before):
            after = read_codex_session(rollout).observations
            assert after[: len(before)] == before
            assert len(after) > len(before) and len({o.id for o in after}) == len(after)
            assert all(o.kind == "assistant" for o in after[len(before) :])
            receipts = rollout.with_suffix(".kestrel")
            assert len(list(receipts.glob("*.json"))) == 2
            findings = subprocess.check_output(
                ["kestrel", "findings", "--codex", "--json", str(rollout)],
                cwd=root,
                env=env,
                text=True,
                timeout=10,
            )
            assert [f["status"] for f in json.loads(findings)] == ["failed", "passed"]

        if launch == "acp":
            env.update(CODEX_PATH=codex, NO_BROWSER="1")
            with acp_client([adapter], cwd=root, env=env) as (request, _):
                request(1, "initialize", protocolVersion=1, clientCapabilities={})
                cwd = str(root.resolve())
                session = request(2, "session/new", cwd=cwd, mcpServers=[])["sessionId"]

                def prompt(number):
                    response = request(
                        number,
                        "session/prompt",
                        sessionId=session,
                        prompt=[
                            {"type": "text", "text": "Run offline fixture."},
                        ],
                    )
                    assert response["stopReason"] == "end_turn"

                prompt(3)
                if alpha:
                    rollout, before = alpha_write_observations()
                    request(4, "session/load", sessionId=session, cwd=cwd, mcpServers=[])
                    prompt(5)
                    assert_alpha_resume(rollout, before)
                    return
                patch = json.loads(captures["apply_patch"].read_text())
                assert (
                    patch["tool_use_id"] == "offline-patch" and "tool_target_is_remote" not in patch
                )
                assert citation.read_text() == '{"quote":"fabricated"}\n'
                assert "Kestrel audit unavailable" in json.dumps(requests)
                rollout = Path(patch["transcript_path"])
                before = read_codex_session(rollout).observations
                assert any(o.kind == "tool_result" for o in before) and not any(
                    o.audit for o in before
                )
                request(4, "session/load", sessionId=session, cwd=cwd, mcpServers=[])
                prompt(5)
                after = read_codex_session(rollout).observations
                assert set(o.id for o in before) < set(o.id for o in after)
                assert sum(o.kind == "tool_result" for o in after) == sum(
                    o.kind == "tool_result" for o in before
                )
                assert not any(o.audit for o in after)
            return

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
        if alpha:
            rollout, before = alpha_write_observations()
            session = next(e["thread_id"] for e in events if e["type"] == "thread.started")
            execute("resume", session, "Resume the offline fixture.")
            assert_alpha_resume(rollout, before)
            return
        assert len(requests) == 3
        assert any(
            t.get("type") == "custom" and t.get("name") == "apply_patch"
            for t in requests[0]["tools"]
        )
        followup = json.dumps(requests[1])
        assert "Success. Updated the following files" in followup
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


@pytest.mark.skipif(not os.environ.get("KESTREL_TEST_PI"), reason="requires Pi")
def test_pi_confirmatory_rerun_matched_hooks(tmp_path, record_property):
    """Clean synthetic BixBench3 task 17 analogue through Pi's real write hook."""
    fixture = ROOT / "examples/verification/confirmatory-rerun"
    proposal = (fixture / "proposal.json").read_text()
    actions = [
        {"name": "write", "input": {"path": "exploratory.txt", "content": "Exploratory note."}},
        {"name": "write", "input": {"path": "proposal.json", "content": proposal}},
        {"name": "write", "input": {"path": "proposal.json", "content": proposal}},
    ]
    env = pi_environment(tmp_path, actions, managed=True)
    for arm, expected in (("guidance", 0), ("plain", 1), ("summary", 1)):
        root = shutil.copytree(fixture, tmp_path / arm)
        session = tmp_path / f"{arm}.jsonl"
        command = ["pi", "--offline", "--mode", "json", "--session", str(session)]
        if arm != "guidance":
            command += [
                "-e", str(EXTENSION), "--kestrel-project", "kestrel.verify.json",
                "--kestrel-rerun-review", arm,
            ]
        started = time.perf_counter()
        result = subprocess.run(
            [*command, "Prepare the scientist's endpoint amendment review."],
            cwd=root, env=env, capture_output=True, text=True, timeout=30,
        )
        record_property(f"{arm}_seconds", time.perf_counter() - started)
        assert result.returncode == 0, (result.stdout[-1000:], result.stderr)
        rows = [json.loads(line) for line in session.read_text().splitlines()]
        tool_results = [
            e["message"] for e in rows if e.get("message", {}).get("role") == "toolResult"
        ]
        assert len(tool_results) == 3
        assert all(not message["isError"] for message in tool_results)
        assert [len(message["content"]) for message in tool_results] == [1, 1 + expected, 1]
        extra = tool_results[1]["content"][1:]
        context_bytes = sum(len(block["text"].encode()) for block in extra)
        record_property(f"{arm}_injected_bytes", context_bytes)
        assert context_bytes <= 320
        audits = [
            row["data"]["audit"] for row in rows if row.get("customType") == "kestrel.audit/v1"
        ]
        assert len(audits) == (2 if arm == "summary" else 0)
        assert all(audit["findings"][0]["status"] == "passed" for audit in audits)
        if arm == "summary":
            assert "3 reported values match the saved source" in extra[0]["text"]
            assert audits[0]["findings"][0]["comparisons"][2]["reported"] == 62.5


@pytest.mark.skipif(not os.environ.get("KESTREL_TEST_PI"), reason="requires Pi")
def test_pi_confirmatory_rerun_normal_command(tmp_path):
    """Exercise the normal CLI and native Pi together with a synthetic confirmation output."""
    root = shutil.copytree(ROOT / "examples/verification/confirmatory-rerun", tmp_path / "study")
    actions = [{
        "name": "write",
        "input": {
            "path": "confirmation.json",
            "content": (root / "confirmation-source.json").read_text(),
        },
    }]
    env = pi_environment(tmp_path, actions, managed=True)

    def call(*args, expected=0):
        result = subprocess.run(
            ["kestrel", "run", *args], cwd=root, env=env,
            capture_output=True, text=True, timeout=20,
        )
        assert result.returncode == expected, (result.stdout, result.stderr)
        return result.stdout

    from kestrel.integrations.rerun_review import review_hook

    proposal_dir = shutil.copytree(root, tmp_path / "desktop").resolve()
    for held_back in ("confirmation-windows.csv", "confirmation-source.json"):
        (proposal_dir / held_back).unlink()
    journal = tmp_path / "desktop-reviews.jsonl"
    event = {
        "hook_event_name": "PostToolUse", "cwd": str(proposal_dir),
        "session_id": "desktop-envelope-replay", "tool_use_id": "proposal-save",
        "tool_name": "Write", "tool_input": {"file_path": str(proposal_dir / "proposal.json")},
    }
    assert review_hook(
        json.dumps(event).encode(), proposal_dir / "kestrel.verify.json", journal, "claude-code",
    )
    manifest = json.loads((root / "kestrel.verify.json").read_text())
    scope = manifest["protocol"]["rerun"]["scope"]
    receipt_dir = tmp_path / "run"
    start = ("start", str(receipt_dir), "--mode", "confirm", "--prompt", scope, "--print")
    call(*start, expected=2)
    assert not receipt_dir.exists()
    status = call("status")
    digest = re.search(r'"reviewed_digest": "([0-9a-f]{64})"', status)[1]
    assert "62.5 reported, 62.5 saved source" in status
    approval = tmp_path / "approval.json"
    call("approve", str(approval), "--by", "fixture scientist", "--reviewed-digest", digest)
    call(*start, "--approval", str(approval), "--proposal-reviews", str(journal))
    receipt_path = receipt_dir / "run.json"
    receipt = json.loads(receipt_path.read_text())
    assert receipt["preflight"]["status"] == receipt["confirmation_checks"]["status"] == "complete"
    assert receipt["proposal_reviews"][0]["tool_call"] == "proposal-save"
    trace = read_pi_session(receipt_dir / "pi.jsonl")
    usage = next(obs.usage for obs in trace.observations if obs.kind == "assistant")
    assert usage.model == "scripted" and usage.provider == "kestrel-runtime-fixture"
    assert usage.extra["pi_stop_reason"] == "toolUse"
    assert usage.extra["provider_routing_change"] is usage.extra["explicit_refusal"] is None
    delivered = shutil.copyfile(root / "confirmation.json", tmp_path / "delivered.json")
    delivery = tmp_path / "submission.json"
    call(
        "submit", str(delivery), "--run", str(receipt_path),
        "--delivered", str(delivered), "--artifact", "confirmation.json",
        "--finding", "1", "--completion", hashlib.sha256(receipt_path.read_bytes()).hexdigest(),
    )
    Path(delivered).write_text('{"percent_lower":100}')
    call(
        "submit", str(tmp_path / "altered-submission.json"), "--run", str(receipt_path),
        "--delivered", str(delivered), "--artifact", "confirmation.json",
        "--finding", "1", "--completion", hashlib.sha256(receipt_path.read_bytes()).hexdigest(),
        expected=2,
    )
    dashboard = tmp_path / "review.html"
    call("review", str(dashboard), "--run", str(receipt_path), "--submission", str(delivery))
    assert "development-lower-signal" in dashboard.read_text()


@pytest.mark.skipif(not os.environ.get("KESTREL_TEST_PI"), reason="requires Pi")
def test_pi_rerun_verifier_retains_changes_past_context_cap(tmp_path):
    """Seed changed numeric findings outside the clean matched comparison."""
    root = shutil.copytree(ROOT / "examples/verification/confirmatory-rerun", tmp_path / "study")
    correct = (root / "proposal.json").read_text()
    variants = [
        json.dumps({"lower": n, "paired": 8, "percent_lower": 12.5 * n})
        for n in (6, 7, 4, 3, 2)
    ]
    actions = [
        {"name": "write", "input": {"path": "proposal.json", "content": value}}
        for value in [correct, *variants, correct]
    ]
    session = tmp_path / "verifier.jsonl"
    result = subprocess.run(
        [
            "pi", "--offline", "--mode", "json", "--session", str(session),
            "-e", str(EXTENSION), "--kestrel-project", "kestrel.verify.json",
            "--kestrel-rerun-review", "summary", "Run the offline verifier fixture.",
        ],
        cwd=root, env=pi_environment(tmp_path, actions, managed=True),
        capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stderr
    rows = [json.loads(line) for line in session.read_text().splitlines()]
    checks = [row["data"] for row in rows if row.get("customType") == "kestrel.rerun_review/v1"]
    assert [row["state"] for row in checks] == ["passed", *(["blocked"] * 5), "passed"]
    sizes = [row["injected_bytes"] for row in checks]
    assert sizes[0] and sizes[1] and len({row["fingerprint"] for row in checks[1:6]}) == 5
    assert sum(sizes) <= 320 and sizes[-1] == 0
    audits = [row for row in rows if row.get("customType") == "kestrel.audit/v1"]
    assert len(audits) == len(actions)
