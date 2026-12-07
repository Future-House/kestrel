"""OpenCode import tests use only local synthetic exports."""

import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from typer.testing import CliRunner

from kestrel.cli import app

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "verification"


def test_open_code_step_totals_are_not_duplicated_or_inferred(tmp_path):
    path = tmp_path / "export.json"
    header = {"id": "session", "version": "1.19.6", "tokens": {"total": 99}}
    fields = {"role": "assistant", "id": "message", "sessionID": "session"}
    steps = [
        {
            "type": "step-finish",
            "sessionID": "session",
            "messageID": "message",
            "id": f"step-{i}",
            "tokens": tokens,
            "cost": 0,
        }
        for i, tokens in enumerate([{"total": 8}, {"total": 12}, {"input": 0}])
    ]
    export = {
        "info": header,
        "messages": [{"info": {**fields, "tokens": {"total": 12}}, "parts": steps}],
    }
    path.write_text(json.dumps(export, indent=2))
    cli = CliRunner()
    args = ["usage", "--opencode", "--json", str(path)]
    invalid = cli.invoke(app, args)
    assert invalid.exit_code != 0 and "compact" in invalid.output
    path.write_text(json.dumps(export))
    result = cli.invoke(app, args)
    assert result.exit_code == 0, result.output
    totals = json.loads(result.stdout)["totals"]
    assert totals["known_token_subtotals"]["total"] == 20
    assert totals["token_coverage"]["total"] == 2 and totals["assistant_messages"] == 3
    assert totals["tokens"]["total"] is None and totals["costs"] == []
    assert cli.invoke(app, [*args, str(path)]).exit_code != 0


@pytest.mark.skipif(
    not os.environ.get("KESTREL_TEST_OPENCODE_BIN"), reason="requires OpenCode 1.19.6"
)
@pytest.mark.parametrize("launch,advisory", [("cli", False), ("cli", True), ("acp", True)])
def test_open_code_native_write_feedback_and_resume(tmp_path, launch, advisory, acp_client):
    opencode = os.environ["KESTREL_TEST_OPENCODE_BIN"]
    assert subprocess.check_output([opencode, "--version"], text=True).strip() == "1.19.6"
    root = shutil.copytree(EXAMPLE, tmp_path / "study").resolve()
    citation = root / "citation.json"
    corrected = citation.read_text()
    outside = root.parent / "outside.json"
    requests = []
    plugin = ROOT / "src/kestrel/integrations/opencode.ts"

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            is_turn = any(
                t.get("function", {}).get("name") == "write" for t in body.get("tools", [])
            )
            if is_turn:
                requests.append(body)
            n = len(requests) if is_turn else 0
            if self.path != "/v1/chat/completions" or n > 6:
                self.send_error(400, "unexpected offline request")
                return
            metadata = {
                "id": "chatcmpl-fixture",
                "object": "chat.completion.chunk",
                "created": 12345678,
                "model": "fixture",
            }
            change = {
                1: (citation, '{"quote":"fabricated"}'),
                2: (outside, '{"quote":"outside"}'),
                3: (citation, corrected),
            }.get(n)
            delta = {"role": "assistant", "content": "Offline fixture complete."}
            finish = "stop"
            if change and (n == 1 or "Check the source version" in json.dumps(body)):
                path, content = change
                delta = {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": f"fixture-write-{n}",
                            "type": "function",
                            "function": {
                                "name": "write",
                                "arguments": json.dumps(
                                    {"filePath": str(path), "content": content}
                                ),
                            },
                        }
                    ],
                }
                finish = "tool_calls"
            chunks = [
                dict(metadata, choices=[{"index": 0, "delta": delta, "finish_reason": None}]),
                dict(metadata, choices=[{"index": 0, "delta": {}, "finish_reason": finish}]),
                dict(
                    metadata,
                    choices=[],
                    usage={"prompt_tokens": 13, "completion_tokens": 7, "total_tokens": 20},
                ),
            ]
            data = (
                "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    env = {
        "HOME": str(tmp_path),
        "PATH": os.environ["PATH"],
        "OPENCODE_DISABLE_MODELS_FETCH": "true",
        "OPENCODE_DISABLE_AUTOUPDATE": "true",
        "OPENCODE_DISABLE_LSP_DOWNLOAD": "true",
        "OFFLINE_API_KEY": "offline-fixture",
        "npm_config_audit": "false",
        "npm_config_fund": "false",
        "KESTREL_PYTHON": sys.executable,
        "KESTREL_PROJECT": str(root / "kestrel.verify.json"),
        "KESTREL_ADVISORY": "1" if advisory else "0",
        "KESTREL_SKIP_DOTENV": "1",
    }
    for key in ("CONFIG", "DATA", "CACHE", "STATE"):
        env[f"XDG_{key}_HOME"] = str(tmp_path / key.lower())
    kestrel = shutil.which("kestrel")
    assert kestrel, "Install the Kestrel wheel and place its executable on PATH."

    def invoke(executable: str, *arguments: str | Path):
        result = subprocess.run(
            [executable, *map(str, arguments)],
            cwd=root,
            env=env,
            text=True,
            capture_output=True,
            timeout=25,
        )
        assert result.returncode == 0, result.stderr or result.stdout
        return result.stdout

    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        (root / "opencode.json").write_text(
            json.dumps(
                {
                    "model": "offline/fixture",
                    "plugin": [plugin.as_uri()],
                    "permission": {"edit": "allow", "external_directory": "allow"},
                    "lsp": False,
                    "provider": {
                        "offline": {
                            "env": ["OFFLINE_API_KEY"],
                            "name": "Fixture",
                            "npm": "@ai-sdk/openai-compatible",
                            "options": {"baseURL": f"http://127.0.0.1:{server.server_port}/v1"},
                            "models": {"fixture": {"name": "Fixture"}},
                        }
                    },
                }
            )
        )

        def export_session(session_id, *, sanitize=False):
            args = ["--sanitize"] if sanitize else []
            exported = invoke(opencode, "export", "--pure", *args, session_id)
            path = tmp_path / ("sanitized.json" if sanitize else "export.json")
            path.write_text(json.dumps(json.loads(exported), separators=(",", ":")) + "\n")
            return path

        def cli(*args):
            output = invoke(opencode, "run", "--format", "json", *args)
            return [json.loads(line) for line in output.splitlines()]

        def status(path):
            findings = json.loads(invoke(kestrel, "findings", "--opencode", "--json", path))
            return [finding["status"] for finding in findings]

        def verify_writes(session_id):
            assert len(requests) == 4, [body.get("model") for body in requests]
            path = export_session(session_id)
            assert (
                citation.read_text() == corrected and outside.read_text() == '{"quote":"outside"}'
            )
            assert "Kestrel verification (advisory)" in json.dumps(requests[1])
            writes = [
                part["state"]
                for entry in json.loads(path.read_text())["messages"]
                for part in entry["parts"]
                if part["type"] == "tool" and part["tool"] == "write"
            ]
            assert len(writes) == 3 and all(write["status"] == "completed" for write in writes)
            assert all(write["output"].startswith("Wrote file successfully.") for write in writes)
            assert "kestrel.audit/v1" not in writes[1]["metadata"]
            assert "Kestrel verification" not in writes[1]["output"]
            assert status(path) == ["failed", "passed"]

        if launch == "cli":
            session_id = cli("Run offline fixture.")[-1]["sessionID"]
            if not advisory:
                assert len(requests) == 2
                assert citation.read_text() == '{"quote":"fabricated"}' and not outside.exists()
                followup = json.dumps(requests[1])
                assert "Wrote file successfully." in followup
                assert "Kestrel verification" not in followup and "kestrel.audit/v1" not in followup
                assert status(export_session(session_id)) == ["failed"]
                return
            verify_writes(session_id)
            assert (
                cli("--session", session_id, "Resume offline fixture.")[-1]["sessionID"]
                == session_id
            )
        else:
            with acp_client([opencode, "acp", "--cwd", str(root)], cwd=root, env=env) as (
                request,
                updates,
            ):

                def prompt(number, text):
                    result = request(
                        number,
                        "session/prompt",
                        sessionId=session_id,
                        prompt=[{"type": "text", "text": text}],
                    )
                    assert result["stopReason"] == "end_turn"

                request(1, "initialize", protocolVersion=1, clientCapabilities={})
                session_id = request(2, "session/new", cwd=str(root), mcpServers=[])["sessionId"]
                prompt(3, "Run offline fixture.")
                assert "Kestrel verification (advisory)" in json.dumps(updates)
                verify_writes(session_id)
                request(4, "session/load", sessionId=session_id, cwd=str(root), mcpServers=[])
                prompt(5, "Resume offline fixture.")
        assert len(requests) == 5 and all(body["model"] == "fixture" for body in requests)
        export = export_session(session_id)
        assert status(export) == ["failed", "passed"]
        report = tmp_path / "report"
        invoke(kestrel, "report", "--opencode", "--private", "--out", report, export)
        record = json.loads((report / "research.json").read_text())
        assert [f["status"] for f in record["findings"]] == ["failed", "passed"]
        assert "fabricated" not in json.dumps(record)
        sanitized = export_session(session_id, sanitize=True)
        assert status(sanitized) == []
        result = json.loads(invoke(kestrel, "usage", "--opencode", "--json", sanitized))
        assert result["sessions"] == 1 and result["totals"]["tokens"]["total"] == 100
        assert result["totals"]["tokens"]["cached"] is None and result["totals"]["costs"] == []
        assert result["records"][0]["source_format"] == "opencode_export/v1"
    finally:
        server.shutdown()
        server.server_close()
