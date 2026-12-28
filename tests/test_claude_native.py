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
    """Return the next scripted tool call for a thread, then a final message.

    A subagent's first message is the prompt its parent wrote, which selects its script.
    Each response reports a distinct power of two as input, so a sum shows which were counted.
    """

    def log_message(self, *_args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        requests, scripts = self.server.requests, self.server.scripts
        if "count_tokens" in self.path or len(requests) > 8:
            self.send_error(404)
            return
        opening = json.dumps(body["messages"][0])
        thread = next((name for name in scripts if name and name in opening), "")
        actions = scripts[thread]
        step = sum(name == thread for name, _ in requests)
        requests.append((thread, body))
        block, delta = {"type": "text", "text": ""}, {"type": "text_delta", "text": "Complete."}
        if step < len(actions):
            name, arguments = actions[step]
            block = {"type": "tool_use", "id": f"offline-{thread}{step}", "name": name, "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(arguments)}
        reason = "tool_use" if step < len(actions) else "end_turn"
        events = [
            {"type": "message_start", "message": {
                "id": f"msg_offline_{thread}{step}", "type": "message", "role": "assistant",
                "model": body["model"], "content": [], "stop_reason": None, "stop_sequence": None,
                "usage": {"input_tokens": 2 ** (len(requests) - 1), "output_tokens": 1,
                          "cache_read_input_tokens": 3, "cache_creation_input_tokens": 2}}},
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


class Native:
    """Run the installed Claude Code and Kestrel commands in an isolated home directory."""

    def __init__(self, home):
        self.home, self.config = home, home / "claude-config"
        self.claude, self.kestrel = shutil.which("claude"), shutil.which("kestrel")
        assert self.claude and self.kestrel, "Place Claude Code and Kestrel on PATH."
        self.environment = {
            "PATH": os.environ["PATH"], "HOME": str(home), "CLAUDE_CONFIG_DIR": str(self.config),
            "KESTREL_SKIP_DOTENV": "1", "ANTHROPIC_API_KEY": "offline-fixture",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_TELEMETRY": "1",
            "DISABLE_ERROR_REPORTING": "1",
        }

    def run(self, *arguments, cwd):
        done = subprocess.run([self.kestrel, *arguments], cwd=cwd, env=self.environment, text=True,
                              capture_output=True, timeout=30)
        assert done.returncode == 0, done.stderr
        return done.stdout

    def adapter(self, action, study):
        flags = ("--project",) if action == "init" else ()
        return self.run(action, "--agent", "claude-code", *flags, "--apply", cwd=study)

    def study(self, name, *allowed, instrumented=True):
        study = self.home / name
        shutil.copytree(EXAMPLE, study)
        settings = study / ".claude" / "settings.local.json"
        settings.parent.mkdir()
        settings.write_text(json.dumps({"permissions": {"allow": list(allowed)}}))
        if instrumented:
            self.adapter("init", study)
        return study, settings

    def session(self, study, actions, *, tools="Read,Write", **subagents):
        server = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedProvider)
        server.requests, server.scripts = [], {"": actions, **subagents}
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            # Normal permission mode. Without a prompt surface, unapproved actions are denied.
            done = subprocess.run(
                [self.claude, "-p", "Run the offline paired-window fixture.", "--model",
                 "claude-sonnet-4-5", "--tools", tools, "--output-format", "json",
                 "--strict-mcp-config", "--permission-prompts", "none"],
                cwd=study, text=True, capture_output=True, timeout=45, stdin=subprocess.DEVNULL,
                env={**self.environment,
                     "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}"},
            )
        finally:
            server.shutdown()
            server.server_close()
        assert done.returncode == 0, done.stderr or done.stdout
        assert len(server.requests) == sum(len(steps) + 1 for steps in server.scripts.values())
        context = json.dumps(server.requests)
        for text in ("kestrel.audit/v1", "kestrel.monitor/v1", "Kestrel verification",
                     "Kestrel audit"):
            assert text not in context
        response = json.loads(done.stdout)
        [path] = self.config.glob(f"projects/*/{response['session_id']}.jsonl")
        return response, path


def edit_hook(settings, change):
    """Alter the installed command in place, as a damaged or slow installation would."""
    saved = json.loads(settings.read_text())
    hook = saved["hooks"]["PostToolUse"][0]["hooks"][0]
    hook["command"] = change(hook["command"])
    settings.write_text(json.dumps(saved))


def write(path):
    return "Write", {"file_path": str(path), "content": RESULT}


@pytest.mark.skipif(not os.environ.get("KESTREL_TEST_CLAUDE"), reason="requires Claude Code")
def test_native_writes_link_to_audits_under_a_file_specific_edit_rule(tmp_path):
    native = Native(tmp_path)

    def session(study, target):
        response, path = native.session(study, [
            ("Read", {"file_path": str(study / "confirmation-windows.csv")}),
            write(study / target),
        ])
        return response, read_claude_session(path)

    def case(name):
        allowed = "notes.json" if name == "unmatched" else "confirmation.json"
        study, settings = native.study(
            name, f"Edit(/{allowed})", instrumented=name != "uninstrumented")
        if name == "broken":
            edit_hook(settings, lambda command: "/missing/python " + command.partition(" ")[2])
        target = "unapproved.json" if name == "denied" else allowed
        response, observed = session(study, target)
        if name == "approved":
            native.adapter("uninstall", study)
            assert json.loads(settings.read_text()) == {
                "permissions": {"allow": [f"Edit(/{allowed})"]}}
            (study / target).unlink()
            _, removed = session(study, target)
            assert not [o for o in removed.observations if o.kind == "verification"]
            native.adapter("init", study)
            (study / target).unlink()
            _, again = session(study, target)
            assert [o.monitor_outcome for o in again.observations if o.audit] == ["checked"]
        return name, (study / target).exists(), response, observed

    names = ("approved", "denied", "unmatched", "broken", "uninstrumented")
    with ThreadPoolExecutor(3) as pool:
        cases = {name: rest for name, *rest in pool.map(case, names)}

    for name, (written, response, observed) in cases.items():
        read, saved = [o for o in observed.observations if o.kind == "tool_result"]
        assert read.tool_name == "Read" and not read.failed
        assert saved.tool_name == "Write" and written is (name != "denied")
        assert saved.tool_denial == ("permission-rule" if name == "denied" else None)
        assert len(response["permission_denials"]) == (name == "denied")
        checks = [o for o in observed.observations if o.kind == "verification"]
        outcomes = {"approved": "checked", "unmatched": "no_matching_subject",
                    "broken": "unavailable"}
        assert [o.monitor_outcome for o in checks] == [outcomes[n] for n in [name] if n in outcomes]
        assert all(o.tool_result_id == saved.id for o in checks)
        if name == "approved":
            assert {f.status for f in checks[0].audit.findings} == {"passed"}
        [total] = [o.usage for o in observed.observations if o.kind == "session_usage"]
        assert total.cost.amount == pytest.approx(response["total_cost_usd"])
        assert total.tokens.input == 0b111 and total.tokens.total == 25
        assert total.completeness == "complete"

    native.run("watch-sessions", "--out", str(tmp_path / "watch"), "--once", cwd=tmp_path)
    labels = payload(tmp_path / "watch" / "review.html")["index"]["session_labels"]
    assert {observed.session_id for _, _, observed in cases.values()} <= set(labels)


@pytest.mark.skipif(not os.environ.get("KESTREL_TEST_CLAUDE"), reason="requires Claude Code")
def test_native_slow_cancelled_notebook_and_subagent_writes(tmp_path):
    native = Native(tmp_path)

    def slow():
        study, settings = native.study("slow", "Edit(/confirmation.json)")
        patch = tmp_path / "slow-audit"
        patch.mkdir()
        (patch / "sitecustomize.py").write_text(
            "import time, kestrel.verification as v\nv.audit = lambda *a, **k: time.sleep(30)\n")
        edit_hook(settings, lambda command: f"PYTHONPATH={patch} {command}")
        return native.session(study, [write(study / "confirmation.json")])

    def cancelled():
        study, settings = native.study("cancelled", "Edit(/confirmation.json)")
        edit_hook(settings, lambda command: f"sleep 30; {command}")
        return native.session(study, [write(study / "confirmation.json")])

    def notebook():
        study, _ = native.study("notebook", "Edit(/analysis.ipynb)", "Edit(/confirmation.json)",
                                "Bash(cp:*)", instrumented=False)
        cell = {"cell_type": "code", "id": "a1", "metadata": {}, "source": ["1"], "outputs": [],
                "execution_count": None}
        (study / "analysis.ipynb").write_text(json.dumps(
            {"cells": [cell], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}))
        manifest = json.loads((study / "kestrel.verify.json").read_text())
        role = next(iter(manifest["subjects"][0]["evidence"]))
        manifest["subjects"][0]["evidence"][role] = "analysis.ipynb"
        (study / "kestrel.verify.json").write_text(json.dumps(manifest))
        native.adapter("init", study)
        path = str(study / "analysis.ipynb")
        return native.session(study, [
            ("Read", {"file_path": path}),
            ("NotebookEdit", {"notebook_path": path, "cell_id": "a1", "new_source": "2"}),
            ("Bash", {"command": "cp proposal.json confirmation.json", "description": "Copy"}),
        ], tools="Read,NotebookEdit,Bash")

    def subagent():
        study, _ = native.study("subagent", "Edit(/confirmation.json)", "Agent")

        def launch(prompt):
            return "Agent", {"description": "Offline step", "prompt": prompt,
                             "subagent_type": "general-purpose", "run_in_background": False}

        return native.session(
            study, [launch("OUTER step")], tools="Agent,Read,Write",
            OUTER=[launch("INNER step")],
            INNER=[write(study / "confirmation.json"), write(study / "unapproved.json")])

    with ThreadPoolExecutor(4) as pool:
        jobs = {job.__name__: pool.submit(job) for job in (slow, cancelled, notebook, subagent)}
        cases = {name: job.result() for name, job in jobs.items()}

    def checks(session):
        return [(o.tool_name, o.monitor_outcome, o.monitor_reason)
                for o in session.observations if o.kind == "verification"]

    observed = {name: read_claude_session(path) for name, (_, path) in cases.items()}
    assert checks(observed["slow"]) == [("Write", "unavailable", "audit_interrupted")]
    # Claude Code saves a cancelled hook without its command, so Kestrel claims nothing.
    assert '"hook_cancelled"' in cases["cancelled"][1].read_text()
    assert checks(observed["cancelled"]) == []
    # The copy made by the Bash command changed declared evidence and was not checked.
    assert checks(observed["notebook"]) == [("NotebookEdit", "checked", None)]

    response, path = cases["subagent"]
    agents = [read_claude_session(item) for item in
              sorted(path.with_suffix("").glob("subagents/agent-*.jsonl"))]
    [outer] = [item for item in agents if item.parent_session_id == response["session_id"]]
    [inner] = [item for item in agents if item.parent_session_id == outer.session_id]
    assert len(agents) == 2
    assert checks(inner) == [("Write", "checked", None)]
    denials = [o.tool_denial for o in inner.observations if o.kind == "tool_result"]
    assert denials == [None, "permission-rule"]
    assert checks(outer) == checks(observed["subagent"]) == []
    # Claude Code's session total already holds every subagent request, once.
    threads = (observed["subagent"], outer, inner)
    responses = [sum(o.kind == "assistant" for o in item.observations) for item in threads]
    [total] = [o.usage for o in observed["subagent"].observations if o.kind == "session_usage"]
    assert responses == [2, 2, 3] and total.tokens.input == 0b1111111
    assert total.tokens.total == sum(
        o.usage.tokens.total for item in threads for o in item.observations
        if o.kind == "assistant")

    native.run("watch-sessions", "--out", str(tmp_path / "watch"), "--once", cwd=tmp_path)
    index = payload(tmp_path / "watch" / "review.html")["index"]
    assert {(item["parent"]["session_id"], item["child_session_id"])
            for item in index["workers"]} == {
        (response["session_id"], outer.session_id), (outer.session_id, inner.session_id)}
