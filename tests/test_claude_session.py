import json
import re
from pathlib import Path

from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.integrations.claude_session import read_claude_session
from kestrel.reports.provenance import observation_ref, read_record_bytes


def row(uuid, content, *, session="sample", cwd="/synthetic", message_id="msg_a", **fields):
    kind = fields.pop("type", "assistant")
    message = {"role": kind, "content": content, "id": message_id, **fields.pop("message", {})}
    return (
        json.dumps(
            {
                "type": kind,
                "sessionId": session,
                "uuid": uuid,
                "cwd": cwd,
                "isSidechain": False,
                "message": message,
                **fields,
            }
        )
        + "\n"
    ).encode()


def test_claude_keeps_final_response_row_and_does_not_assume_zero(tmp_path):
    path = tmp_path / "session.jsonl"
    usage = {"input_tokens": 5, "output_tokens": 1, "cache_read_input_tokens": 2}
    path.write_bytes(
        row("a", [{"type": "tool_use", "id": "write", "name": "Write"}], message={"usage": usage})
        + row("b", [], message={"usage": {**usage, "output_tokens": 7}})
        + row("c", [{"type": "tool_result", "tool_use_id": "write", "is_error": True}], type="user")
        + row("d", [], message_id="side", isSidechain=True, message={"usage": usage})
        + b"{"
    )
    session = read_claude_session(path)
    assert session.ignored_partial_tail and session.complete_lines == 4
    [assistant] = [obs for obs in session.observations if obs.kind == "assistant"]
    assert assistant.usage.tokens.output == 7 and assistant.usage.tokens.total is None
    assert "cache_write_tokens" not in assistant.usage.extra
    ref = observation_ref(session.session_id, assistant.id, source_format=session.source_format)
    assert json.loads(read_record_bytes(session, ref))["uuid"] == "b"
    [result] = [obs for obs in session.observations if obs.kind == "tool_result"]
    assert result.tool_name == "Write" and result.failed is True


def test_discovery_checks_native_cwd_and_ignores_nested_and_symlinked_logs(tmp_path, monkeypatch):
    config = tmp_path / "config"
    cwd = tmp_path / "study-with-dash"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    directory = config / "projects" / re.sub(r"[^a-zA-Z0-9]", "-", str(Path.cwd().resolve()))
    directory.mkdir(parents=True)
    (directory / "ours.jsonl").write_bytes(row("ours", [], cwd=str(cwd.resolve())))
    (directory / "slug-collision.jsonl").write_bytes(
        row(
            "foreign",
            [],
            session="foreign",
            cwd=str(cwd.resolve()).replace("with-dash", "with_dash"),
        )
    )
    (directory / "subagents").mkdir()
    (directory / "subagents" / "nested.jsonl").write_text("not json\n")
    outside = tmp_path / "not-selected.jsonl"
    outside.write_text("not json\n")
    (directory / "link.jsonl").symlink_to(outside)
    result = CliRunner().invoke(app, ["usage", "--claude", "--json"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["sessions"] == 1 and report["records"][0]["session_id"] == "sample"


def test_claude_refuses_conflicting_saved_prefixes_and_source_flags(tmp_path):
    first, second = tmp_path / "first.jsonl", tmp_path / "second.jsonl"
    first.write_bytes(row("a", []))
    second.write_bytes(row("a", []) + row("b", [], message_id="msg_b"))
    cli = CliRunner()
    result = cli.invoke(app, ["usage", "--claude", str(first), str(second)])
    assert result.exit_code != 0 and "Conflicting Claude snapshots" in result.output
    result = cli.invoke(app, ["findings", "--codex", "--claude", str(first)])
    assert result.exit_code != 0 and "Choose only one session format" in result.output


def test_claude_results_retain_only_action_details(tmp_path):
    path = tmp_path / "session.jsonl"
    path.write_bytes(
        row("a", [
            {"type": "tool_use", "id": "read", "name": "Read",
             "input": {"file_path": "/synthetic/notes/lab.md"}},
            {"type": "tool_use", "id": "bash", "name": "Bash",
             "input": {"command": "python3 /synthetic/measure.py"}},
            {"type": "tool_use", "id": "credential", "name": "Bash",
             "input": {"command": "API_TOKEN=example-placeholder run"}},
        ])
        + row("b", [
            {"type": "tool_result", "tool_use_id": call, "content": "private output"}
            for call in ("read", "bash", "credential")
        ], type="user")
    )
    read, bash, credential = [
        obs for obs in read_claude_session(path).observations if obs.kind == "tool_result"
    ]
    assert read.tool_path == "notes/lab.md"
    assert bash.tool_command == "python3 ./measure.py"
    assert credential.tool_command is None
    assert "private output" not in bash.model_dump_json()
