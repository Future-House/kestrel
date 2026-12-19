import json
from pathlib import Path
from uuid import uuid4

from kestrel.integrations.antigravity_session import _hook, read_antigravity_session
from kestrel.verification.run import Approval, project_version


def test_approved_antigravity_write_and_native_advice(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    receipts = tmp_path / "receipts"
    receipts.mkdir()
    manifest = root / "kestrel.verify.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": "kestrel.verification_project/v1",
                "objective": "Reproduce a public result",
                "protocol": {
                    "id": "example",
                    "version": 1,
                    "requirements": [
                        {
                            "id": "verify",
                            "applies_to": "table",
                            "obligation": "Rows match exactly.",
                            "verifier": "numeric_reproduction/v1",
                            "level": "required",
                        }
                    ],
                },
                "outputs": ["result.json"],
                "subjects": [
                    {
                        "id": "table",
                        "kind": "table",
                        "evidence": {
                            "reported": "result.json",
                            "reproduced": "reference.json",
                            "metrics": "metrics.json",
                        },
                    }
                ],
            }
        )
    )
    (root / "metrics.json").write_text(
        '[{"name":"value","path":["value"],"absolute_tolerance":0}]'
    )
    (root / "result.json").write_text('{"value":2}')
    (root / "reference.json").write_text('{"value":1}')
    _, version = project_version(manifest)
    approval = tmp_path / "approval.json"
    # Use the CLI contract, including its exact checked digest.
    from typer.testing import CliRunner

    from kestrel.verification.run import app

    result = CliRunner().invoke(
        app, ["approve", str(approval), "--project", str(manifest),
              "--reviewed-digest", version.project_sha256, "--by", "Reviewer"]
    )
    assert result.exit_code == 0, result.output
    assert Approval.model_validate_json(approval.read_bytes()).approved_by == "Reviewer"
    conversation = str(uuid4())
    identity = {
        "cwd": str(root),
        "workspacePaths": [str(root)],
        "conversationId": conversation,
        "rootConversationId": conversation,
    }
    write = {
        **identity,
        "hookEventName": "PostToolUse",
        "stepIdx": 2,
        "toolCall": {"id": "call", "name": "write_file", "args": {"Path": "result.json"}},
        "result": "Created file.",
    }
    before = {**identity, "hookEventName": "PreInvocation", "initialNumSteps": 3}
    assert _hook({**write, "cwd": str(tmp_path)}, manifest, approval, receipts, "post-tool",
                 True) == {}
    assert list(receipts.iterdir()) == []
    assert _hook(write, manifest, approval, receipts, "post-tool", True) == {}
    emitted = _hook(before, manifest, approval, receipts, "pre-invocation", False)
    message = emitted["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "failed" in message
    assert _hook(before, manifest, approval, receipts, "pre-invocation", False) == {}

    path = tmp_path / conversation / "transcript_full.jsonl"
    path.parent.mkdir()
    receipts.rename(path.with_suffix(".kestrel"))
    write_rows(path, [
        {"step_index": 0, "type": "USER_INPUT", "content": "private prompt"},
        {"step_index": 1, "type": "PLANNER_RESPONSE", "input_tokens": 10,
         "output_tokens": 3, "cache_read_tokens": 50, "tool_calls": [{"name": "write_file"}]},
        {"step_index": 2, "type": "GENERIC", "status": "DONE", "content": "Created file."},
    ])
    observed = read_antigravity_session(path)
    assert observed.observations[-1].advisory is None
    assert observed.observations[1].usage.tokens.total == 13
    write_rows(path, [{
        "step_index": 3, "type": "SYSTEM_MESSAGE",
        "content": "System notice.\n<SYSTEM_MESSAGE>\n"
                   "The following system message was injected by a PreInvocation hook:\n"
                   + message + "\n</SYSTEM_MESSAGE>",
    }], mode="a")
    observed = read_antigravity_session(path)
    assert observed.observations[-1].advisory.message == message.strip()
    assert all("private prompt" not in row.model_dump_json() for row in observed.observations)


def write_rows(path: Path, rows: list[dict], mode: str = "w") -> None:
    with path.open(mode, encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row) + "\n")


def test_antigravity_results_link_only_unambiguous_tool_arguments(tmp_path):
    path = tmp_path / str(uuid4()) / "transcript_full.jsonl"
    path.parent.mkdir()
    first = {"name": "run_command", "args": {"CommandLine": "python3 measure.py"}}
    second = {"name": "run_command", "args": {"CommandLine": "ls"}}
    read = {"name": "read_file", "args": {"Path": "metrics.json"}}
    write_rows(path, [
        {"step_index": 1, "type": "PLANNER_RESPONSE", "tool_calls": [read, first]},
        {"step_index": 2, "type": "GENERIC", "exit_code": 0, "content": "private output"},
        {"step_index": 3, "type": "GENERIC", "content": "Completed\nShowing lines 1-2 of 2"},
        {"step_index": 4, "type": "PLANNER_RESPONSE", "tool_calls": [first, second]},
        {"step_index": 5, "type": "GENERIC", "exit_code": 1},
        {"step_index": 6, "type": "GENERIC", "exit_code": 0},
    ])
    command, read, *ambiguous = [
        obs for obs in read_antigravity_session(path).observations if obs.kind == "tool_result"
    ]
    assert command.tool_command == "python3 measure.py" and command.tool_exit_code == 0
    assert read.tool_path == "metrics.json"
    assert all(obs.tool_command is None for obs in ambiguous)
    assert "private output" not in command.model_dump_json()
