"""Gemini CLI checks use an isolated home and a scripted loopback provider."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import threading
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.integrations.command_hooks import feedback_hook
from kestrel.reports.provenance import reproduce_research_record
from kestrel.verification import Project, audit
from kestrel.verification.builtins import BUILTINS

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "verification"


def test_gemini_revision_and_missing_measurement(tmp_path):
    path = tmp_path / "source.jsonl"
    header = {"sessionId": "session", "projectHash": "demo", "kind": "main"}
    row = {"type": "gemini", "id": "msg"}
    rows = [
        header,
        {**row, "tokens": {"total": 2, "thoughts": 0}},
        {**row, "tokens": {"total": 8}},
        {**row, "id": "unknown"},
        {"$rewindTo": "msg"},
    ]
    path.write_text("".join(json.dumps(record) + "\n" for record in rows) + "{")
    cli = CliRunner()
    usage = cli.invoke(app, ["usage", "--gemini", "--json", str(path)])
    assert usage.exit_code == 0, usage.output
    report = json.loads(usage.stdout)
    assert report["interrupted_sessions"] == 1
    assert report["totals"]["known_token_subtotals"]["total"] == 8
    assert report["totals"]["tokens"]["total"] is None
    assert report["totals"]["token_coverage"]["total"] == 1
    other = tmp_path / "fork.jsonl"
    other.write_text(
        "".join(
            json.dumps(record) + "\n" for record in [{**header, "sessionId": "fork"}, *rows[1:]]
        )
    )
    blocked = cli.invoke(app, ["usage", "--gemini", str(path), str(other)])
    assert blocked.exit_code != 0 and "share native records" in blocked.output


def test_gemini_neither_failed_nor_unapproved_writes_read_evidence(tmp_path, monkeypatch):
    project = tmp_path / "approved" / "kestrel.verify.json"
    artifact = str(project.parent / "citation.json")
    raw = {
        "hook_event_name": "AfterTool",
        "session_id": "demo",
        "tool_name": "write_file",
        "tool_input": {"file_path": artifact},
        "cwd": str(project.parent),
        "tool_response": {"returnDisplay": {"filePath": artifact}},
    }
    variants = [
        dict(raw, cwd=str(tmp_path)),
        dict(raw, tool_response={"error": {"message": "x"}}),
        dict(raw, tool_response={"returnDisplay": {"filePath": "/foreign"}}),
    ]
    monkeypatch.setattr(Path, "read_bytes", lambda path: pytest.fail(f"unexpected read: {path}"))
    for event in variants:
        _, response = feedback_hook(json.dumps(event).encode(), project, harness="gemini")
        assert response == {}


def test_gemini_legacy_command_does_not_emit_advice_by_default(tmp_path):
    root = shutil.copytree(EXAMPLE, tmp_path / "study").resolve()
    artifact = root / "citation.json"
    artifact.write_text('{"quote":"fabricated"}')
    event = {
        "hook_event_name": "AfterTool",
        "session_id": "demo",
        "tool_name": "write_file",
        "tool_input": {"file_path": str(artifact)},
        "cwd": str(root),
        "tool_response": {"returnDisplay": {"filePath": str(artifact)}},
    }
    command = [
        sys.executable,
        "-m",
        "kestrel.integrations.command_hooks",
        "--harness",
        "gemini",
        "--project",
        str(root / "kestrel.verify.json"),
    ]
    options = {
        "input": json.dumps(event),
        "text": True,
        "capture_output": True,
        "timeout": 10,
        "check": True,
        "env": {**os.environ, "KESTREL_GEMINI_LOCAL": "1"},
    }
    assert json.loads(subprocess.run(command, **options).stdout) == {}
    advisory = subprocess.run([*command, "--mode", "advisory"], **options)
    assert (
        "Check the source" in json.loads(advisory.stdout)["hookSpecificOutput"]["additionalContext"]
    )


@pytest.mark.skipif(
    not os.environ.get("KESTREL_TEST_GEMINI_BIN"), reason="requires Gemini CLI 0.72.0"
)
@pytest.mark.parametrize("launch", ["cli", "acp"])
def test_gemini_native_write_feedback_and_session_import(tmp_path, launch, acp_client):
    gemini = os.environ["KESTREL_TEST_GEMINI_BIN"]
    assert subprocess.check_output([gemini, "--version"], text=True).strip() == "0.72.0"
    root = shutil.copytree(EXAMPLE, tmp_path / "study")
    citation = root / "citation.json"
    corrected = citation.read_text()
    citation.unlink()
    home = tmp_path / "home"
    config = home / ".gemini"
    config.mkdir(parents=True)
    (config / "trustedFolders.json").write_text(json.dumps({str(root.resolve()): "TRUST_FOLDER"}))
    (config / "policies").mkdir()
    (config / "policies" / "fixture.toml").write_text(
        '[[rule]]\ntoolName="write_file"\ndecision="allow"\npriority=100\n'
    )
    capture = tmp_path / "hook.json"
    manifest = root.resolve() / "kestrel.verify.json"
    command = shlex.join(
        [
            sys.executable,
            "-m",
            "kestrel.integrations.command_hooks",
            "--harness",
            "gemini",
            "--mode",
            "advisory",
            "--project",
            str(manifest),
        ]
    )
    (config / "settings.json").write_text(
        json.dumps(
            {
                "security": {"auth": {"selectedType": "gemini-api-key"}},
                "telemetry": {"enabled": False},
                "privacy": {"usageStatisticsEnabled": False},
            }
        )
    )
    (root / ".gemini").mkdir()
    (root / ".gemini" / "settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "AfterTool": [
                        {
                            "matcher": "^write_file$",
                            "hooks": [
                                {
                                    "type": "command",
                                    "name": "fixture audit",
                                    "timeout": 5000,
                                    "command": f"tee {shlex.quote(str(capture))} | {command}",
                                }
                            ],
                        }
                    ]
                },
            }
        )
    )
    requests = []
    delivery = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            n = len(requests)
            if (
                n > 4
                or self.path != "/v1beta/models/gemini-2.5-flash:streamGenerateContent?alt=sse"
            ):
                self.send_error(400)
                return
            if capture.exists():
                delivery.append(json.loads(capture.read_text()))
            if n == 1 or (n == 2 and "Check the source version" in json.dumps(body)):
                part = {
                    "functionCall": {
                        "name": "write_file",
                        "args": {
                            "file_path": str(citation.resolve()),
                            "content": '{"quote":"fabricated"}' if n == 1 else corrected,
                        },
                    }
                }
            else:
                part = {"text": "Offline fixture complete."}
            response = {
                "candidates": [
                    {
                        "content": {"role": "model", "parts": [part]},
                        "finishReason": "STOP",
                        "index": 0,
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 13,
                    "candidatesTokenCount": 7,
                    "totalTokenCount": 20,
                },
                "modelVersion": "gemini-2.5-flash",
            }
            data = f"data: {json.dumps(response)}\n\n".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = {
        "HOME": str(home),
        "GEMINI_CLI_HOME": str(home),
        "GEMINI_API_KEY": "fixture",
        "GOOGLE_GEMINI_BASE_URL": f"http://127.0.0.1:{server.server_port}",
        "PATH": os.environ["PATH"],
        "KESTREL_SKIP_DOTENV": "1",
        "KESTREL_GEMINI_LOCAL": "1",
    }
    kestrel = shutil.which("kestrel")
    assert kestrel, "Install the Kestrel wheel and place its executable on PATH."

    def run(executable, *args):
        result = subprocess.run(
            [executable, *map(str, args)],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=25,
        )
        assert result.returncode == 0, result.stderr or result.stdout
        return result.stdout

    def gemini_run(*args):
        return json.loads(
            run(
                gemini,
                "-p",
                "Run offline fixture.",
                "-m",
                "gemini-2.5-flash",
                "--output-format",
                "json",
                *args,
            )
        )["session_id"]

    stack = ExitStack()
    try:
        if launch == "cli":
            session = gemini_run()
        else:
            request, _ = stack.enter_context(
                acp_client([gemini, "--acp", "--model", "gemini-2.5-flash"], cwd=root, env=env)
            )
            request(1, "initialize", protocolVersion=1, clientCapabilities={})
            session = request(2, "session/new", cwd=str(root.resolve()), mcpServers=[])["sessionId"]

            def prompt(number):
                response = request(
                    number,
                    "session/prompt",
                    sessionId=session,
                    prompt=[{"type": "text", "text": "Run offline fixture."}],
                )
                assert response["stopReason"] == "end_turn"

            prompt(3)
            # ACP invokes tools directly instead of the CLI scheduler that dispatches AfterTool.
            assert citation.read_text() == '{"quote":"fabricated"}' and not capture.exists()
            assert "Successfully created and wrote" in json.dumps(requests[1])
            [rollout] = [
                p
                for p in config.glob("tmp/*/chats/session-*.jsonl")
                if json.loads(p.read_text().splitlines()[0]).get("sessionId") == session
            ]
            before = json.loads(run(kestrel, "usage", "--gemini", "--json", rollout))
            assert before["totals"]["tokens"]["total"] == 40
            request(4, "session/load", sessionId=session, cwd=str(root.resolve()), mcpServers=[])
            prompt(5)
            after = json.loads(run(kestrel, "usage", "--gemini", "--json", rollout))
            assert after["totals"]["tokens"]["total"] == 60
            assert after["totals"]["tool_results"] == 1
            assert json.loads(run(kestrel, "findings", "--gemini", "--json", rollout)) == []
            return
        assert len(requests) == 3 and citation.read_text() == corrected
        assert "Kestrel verification (advisory)" in json.dumps(requests[1])
        assert "Successfully created and wrote" in json.dumps(requests[1])
        assert "kestrel.scientific_audit/v1" not in json.dumps(requests)
        assert delivery[0]["hook_event_name"] == "AfterTool"
        assert delivery[0]["tool_response"]["returnDisplay"]["filePath"] == str(citation.resolve())
        findings = audit(
            Project.model_validate_json(manifest.read_bytes()), root, BUILTINS
        ).findings
        assert findings and all(f.status == "passed" for f in findings)
        [rollout] = config.glob("tmp/*/chats/session-*.jsonl")
        receipts = rollout.with_suffix(".kestrel")
        before = {p.name: p.read_bytes() for p in receipts.iterdir()}
        assert len(before) == 2
        raw = capture.read_bytes()
        for local in ("0", "1"):
            replay = subprocess.run(
                shlex.split(command),
                cwd=root,
                env={**env, "KESTREL_GEMINI_LOCAL": local},
                input=raw,
                capture_output=True,
                check=True,
                timeout=5,
            )
            assert (b"[kestrel.audit/v1:" in replay.stdout) == (local == "1")
        assert gemini_run("--resume", "latest") == session
        assert {p.name: p.read_bytes() for p in receipts.iterdir()} == before
        foreign = rollout.parent / "session-foreign.jsonl"
        foreign.write_text(
            json.dumps({"sessionId": "foreign", "projectHash": "foreign", "kind": "main"})
            + "\nnot a record from this project\n"
        )
        alias = tmp_path / "copy.jsonl"
        shutil.copyfile(rollout, alias)
        shutil.copytree(receipts, alias.with_suffix(".kestrel"))
        default = json.loads(run(kestrel, "usage", "--gemini", "--json"))
        copy = json.loads(run(kestrel, "usage", "--gemini", "--json", rollout, alias))
        assert default["totals"] == copy["totals"]
        assert default["totals"]["tokens"]["total"] == 80
        assert default["totals"]["tool_results"] == 2 and default["totals"]["costs"] == []
        (receipts / "interrupted.tmp").write_text('{"audit":')
        findings = json.loads(run(kestrel, "findings", "--gemini", "--json"))
        assert [f["status"] for f in findings] == ["failed", "passed"]
        assert (
            json.loads(run(kestrel, "findings", "--gemini", "--json", rollout, alias)) == findings
        )
        out = tmp_path / "report"
        run(kestrel, "report", "--gemini", "--private", "--out", out)
        saved = (out / "research.json").read_text()
        assert "fabricated" not in saved
        record = json.loads(saved)
        record.pop("artifacts")
        assert reproduce_research_record(record) == record
    finally:
        stack.close()
        server.shutdown()
        server.server_close()
