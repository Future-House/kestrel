import json

import pytest
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.integrations.codex_session import read_codex_session
from kestrel.usage.accounting import summarize_resources


def record(kind, **payload):
    return json.dumps({"type": kind, "payload": payload}).encode() + b"\n"


HEADER = record(
    "session_meta",
    id="sample",
    session_id="sample",
    cli_version="0.174.0",
    history_mode="paginated",
)


def response(usage, **overrides):
    return record(
        "token_usage_record",
        **{
            "thread_id": "sample",
            "session_id": "sample",
            "turn_id": "turn",
            "response_id": "resp",
            "usage": usage,
            "thread_token_usage": {"total_tokens": 999},
            **overrides,
        },
    )


@pytest.mark.parametrize("version", [b"0.174.0", b"0.179.0"])
def test_codex_complete_prefix_and_missing_measurements(tmp_path, version):
    path = tmp_path / "selected.jsonl"
    path.write_bytes(
        HEADER.replace(b"0.174.0", version)
        + response({"input_tokens": 0}) * 2
        + response(None, response_id="unmeasured")
        + response({"total_tokens": 42}, thread_id="another", response_id="other")
        + record("event_msg", type="token_count", info={"total_tokens": 999})
        + b'{"type":'
    )
    session = read_codex_session(path)
    assert session.ignored_partial_tail and session.complete_lines == 6
    report = summarize_resources([session])
    assert report.totals.assistant_messages == 2
    assert report.totals.known_token_subtotals.input == 0
    assert report.totals.known_token_subtotals.total is None
    assert report.totals.token_coverage["input"] == 1
    assert report.totals.costs == []


def test_codex_rejects_unsupported_corrupt_and_conflicting_records(tmp_path):
    path = tmp_path / "a.jsonl"
    path.write_bytes(HEADER.replace(b"0.174.0", b"0.173.0"))
    with pytest.raises(ValueError, match="supported Codex paginated rollout header"):
        read_codex_session(path)
    path.write_bytes(HEADER + b"{}\n")
    with pytest.raises(ValueError, match="complete line 2"):
        read_codex_session(path)
    path.write_bytes(HEADER + response({"total_tokens": 2}) + response({"total_tokens": 4}))
    with pytest.raises(ValueError, match="conflicting Codex response usage"):
        read_codex_session(path)

    path.write_bytes(HEADER + response({"total_tokens": 2}))
    other = tmp_path / "b.jsonl"
    other.write_bytes(HEADER + response({"total_tokens": 4}))
    runner = CliRunner()
    result = runner.invoke(app, ["usage", "--codex", str(path), str(other)])
    assert result.exit_code != 0 and "Conflicting Codex snapshots" in result.output
    result = runner.invoke(app, ["usage", "--codex"])
    assert result.exit_code != 0 and "explicitly" in result.output


def test_codex_command_completion_retains_command_and_exit_code(tmp_path):
    path = tmp_path / "session.jsonl"
    path.write_bytes(HEADER + record(
        "event_msg",
        type="item_completed",
        thread_id="sample",
        item={"type": "CommandExecution", "id": "call",
              "command": ["/bin/zsh", "-lc", "head /synthetic/data.csv"], "cwd": "/synthetic",
              "parsed_cmd": [{"type": "read", "path": "/synthetic/data.csv"}],
              "exit_code": 2, "status": "failed", "aggregated_output": "private output"},
    ))
    result, = read_codex_session(path).observations
    assert result.tool_name == "exec_command"
    assert result.tool_command == "/bin/zsh -lc 'head ./data.csv'"
    assert result.tool_path == "data.csv"
    assert result.tool_exit_code == 2 and result.failed is True
    assert "private output" not in result.model_dump_json()
