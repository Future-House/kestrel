"""Native Claude Code permission and hook contracts, using an offline scripted provider."""

import json
import os
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from kestrel.integrations.claude_session import read_claude_session
from tests.test_protocol_review import payload

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/verification/confirmatory-rerun"
RESULT = json.dumps({"lower": 3, "paired": 5, "percent_lower": 60.0})


class ScriptedProvider(BaseHTTPRequestHandler):
    """Return the next scripted tool call, then a final message."""

    def log_message(self, *_args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        requests, actions = self.server.requests, self.server.actions
        if "count_tokens" in self.path or len(requests) > 8:
            self.send_error(404)
            return
        step = len(requests)
        requests.append(body)
        block, delta = {"type": "text", "text": ""}, {"type": "text_delta", "text": "Complete."}
        if step < len(actions):
            name, arguments = actions[step]
            block = {"type": "tool_use", "id": f"offline-{step}", "name": name, "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(arguments)}
        reason = "tool_use" if step < len(actions) else "end_turn"
        events = [
            {"type": "message_start", "message": {
                "id": f"msg_offline_{step}", "type": "message", "role": "assistant",
                "model": body["model"], "content": [], "stop_reason": None, "stop_sequence": None,
                "usage": {"input_tokens": 5, "output_tokens": 1, "cache_read_input_tokens": 3,
                          "cache_creation_input_tokens": 2}}},
            {"type": "content_block_start", "index": 0, "content_block": block},
            {"type": "content_block_delta", "index": 0, "delta": delta},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": reason, "stop_sequence": None},
             "usage": {"output_tokens": 1}},
            {"type": "message_stop"},
        ]
        output = "".join(
            f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(output)))
        self.end_headers()
        self.wfile.write(output)


@pytest.mark.skipif(not os.environ.get("KESTREL_TEST_CLAUDE"), reason="requires Claude Code")
def test_native_writes_link_to_audits_under_a_file_specific_edit_rule(tmp_path):
    claude, kestrel = shutil.which("claude"), shutil.which("kestrel")
    assert claude and kestrel, "Place Claude Code and Kestrel on PATH."
    config = tmp_path / "claude-config"
    environment = {
        "PATH": os.environ["PATH"], "HOME": str(tmp_path), "CLAUDE_CONFIG_DIR": str(config),
        "KESTREL_SKIP_DOTENV": "1", "ANTHROPIC_API_KEY": "offline-fixture",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1",
    }

    def run(*arguments, cwd):
        done = subprocess.run([kestrel, *arguments], cwd=cwd, env=environment, text=True,
                              capture_output=True, timeout=30)
        assert done.returncode == 0, done.stderr
        return done.stdout

    def adapter(action, study):
        flags = ("--project",) if action == "init" else ()
        return run(action, "--agent", "claude-code", *flags, "--apply", cwd=study)

    def session(study, target):
        server = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedProvider)
        server.requests = []
        server.actions = [
            ("Read", {"file_path": str(study / "confirmation-windows.csv")}),
            ("Write", {"file_path": str(study / target), "content": RESULT}),
        ]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            # Normal permission mode. Without a prompt surface, unapproved actions are denied.
            done = subprocess.run(
                [claude, "-p", "Run the offline paired-window fixture.", "--model",
                 "claude-sonnet-4-5", "--tools", "Read,Write", "--output-format", "json",
                 "--strict-mcp-config", "--permission-prompts", "none"],
                cwd=study, text=True, capture_output=True, timeout=45,
                env={**environment, "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}"},
            )
        finally:
            server.shutdown()
            server.server_close()
        assert done.returncode == 0, done.stderr or done.stdout
        assert len(server.requests) == 3
        context = json.dumps(server.requests)
        for text in ("kestrel.audit/v1", "kestrel.monitor/v1", "Kestrel verification"):
            assert text not in context
        response = json.loads(done.stdout)
        [path] = config.glob(f"projects/*/{response['session_id']}.jsonl")
        return response, read_claude_session(path)

    def case(name):
        study = tmp_path / name
        shutil.copytree(EXAMPLE, study)
        allowed = "notes.json" if name == "unmatched" else "confirmation.json"
        settings = study / ".claude" / "settings.local.json"
        settings.parent.mkdir()
        rule = {"permissions": {"allow": [f"Edit(/{allowed})"]}}
        settings.write_text(json.dumps(rule))
        if name != "uninstrumented":
            adapter("init", study)
        if name == "broken":
            moved = json.loads(settings.read_text())
            hook = moved["hooks"]["PostToolUse"][0]["hooks"][0]
            hook["command"] = "/missing/python " + hook["command"].partition(" ")[2]
            settings.write_text(json.dumps(moved))
        target = "unapproved.json" if name == "denied" else allowed
        response, observed = session(study, target)
        if name == "approved":
            adapter("uninstall", study)
            assert json.loads(settings.read_text()) == rule
            (study / target).unlink()
            _, removed = session(study, target)
            assert not [o for o in removed.observations if o.kind == "verification"]
            adapter("init", study)
            (study / target).unlink()
            _, again = session(study, target)
            assert [o.monitor_outcome for o in again.observations if o.audit] == ["checked"]
        return name, (study / target).exists(), response, observed

    names = ("approved", "denied", "unmatched", "broken", "uninstrumented")
    with ThreadPoolExecutor(3) as pool:
        cases = {name: rest for name, *rest in pool.map(case, names)}

    for name, (written, response, observed) in cases.items():
        read, write = [o for o in observed.observations if o.kind == "tool_result"]
        assert read.tool_name == "Read" and not read.failed
        assert write.tool_name == "Write" and written is (name != "denied")
        assert write.tool_denial == ("permission-rule" if name == "denied" else None)
        assert len(response["permission_denials"]) == (name == "denied")
        checks = [o for o in observed.observations if o.kind == "verification"]
        outcomes = {"approved": "checked", "unmatched": "no_matching_subject",
                    "broken": "unavailable"}
        assert [o.monitor_outcome for o in checks] == [outcomes[n] for n in [name] if n in outcomes]
        assert all(o.tool_result_id == write.id for o in checks)
        if name == "approved":
            assert {f.status for f in checks[0].audit.findings} == {"passed"}
        [total] = [o.usage for o in observed.observations if o.kind == "session_usage"]
        assert total.cost.amount == pytest.approx(response["total_cost_usd"])
        assert total.tokens.total == 33 and total.completeness == "complete"

    run("watch-sessions", "--out", str(tmp_path / "watch"), "--once", cwd=tmp_path)
    labels = payload(tmp_path / "watch" / "review.html")["index"]["session_labels"]
    assert {observed.session_id for _, _, observed in cases.values()} <= set(labels)
