"""OpenCode import tests use only local synthetic exports."""

import json
import os
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from typer.testing import CliRunner

from kestrel.cli import app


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
def test_open_code_process_exports_usage_from_local_provider(tmp_path):
    opencode = os.environ["KESTREL_TEST_OPENCODE_BIN"]
    assert subprocess.check_output([opencode, "--version"], text=True).strip() == "1.19.6"
    root = tmp_path / "project"
    root.mkdir()
    requests = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, body.get("model")))
            if self.path != "/v1/chat/completions" or len(requests) > 3:
                self.send_error(400, "unexpected offline request")
                return
            metadata = {
                "id": "chatcmpl-fixture",
                "object": "chat.completion.chunk",
                "created": 12345678,
                "model": "fixture",
            }
            chunks = [
                dict(
                    metadata,
                    choices=[
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "content": "Offline fixture complete."},
                            "finish_reason": None,
                        }
                    ],
                ),
                dict(metadata, choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}]),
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
        "OFFLINE_API_KEY": "offline-fixture",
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
                    "provider": {
                        "offline": {
                            "env": ["OFFLINE_API_KEY"],
                            "name": "Fixture",
                            "npm": "@ai-sdk/openai-compatible",
                            "options": {"baseURL": f"http://127.0.0.1:{server.server_port}/v1"},
                            "models": {"fixture": {"name": "Fixture"}},
                        }
                    }
                }
            )
        )
        output = invoke(
            opencode,
            "run",
            "--pure",
            "-m",
            "offline/fixture",
            "--format",
            "json",
            "Run offline fixture.",
        )
        steps = [
            r for line in output.splitlines() if (r := json.loads(line))["type"] == "step_finish"
        ]
        assert len(steps) == 1 and steps[0]["part"]["tokens"]["total"] == 20
        assert requests and set(requests) == {("/v1/chat/completions", "fixture")}
        session_id = steps[0]["sessionID"]
        exported = invoke(opencode, "export", "--pure", "--sanitize", session_id)
        export = tmp_path / "export.json"
        export.write_text(json.dumps(json.loads(exported), separators=(",", ":")) + "\n")
        result = json.loads(invoke(kestrel, "usage", "--opencode", "--json", export))
        assert result["sessions"] == 1 and result["totals"]["tokens"]["total"] == 20
        assert result["totals"]["tokens"]["cached"] is None and result["totals"]["costs"] == []
        assert result["records"][0]["source_format"] == "opencode_export/v1"
    finally:
        server.shutdown()
        server.server_close()
