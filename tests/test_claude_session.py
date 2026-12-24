import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.installation import _CLAUDE_MARKER
from kestrel.integrations.claude_session import read_claude_session
from kestrel.integrations.command_hooks import feedback_hook
from kestrel.reports.provenance import observation_ref, read_record_bytes
from kestrel.usage.accounting import summarize_observations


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


def attachment(call, shape, **fields):
    return (json.dumps({
        "type": "attachment", "sessionId": "sample", "uuid": f"hook-{call}", "isSidechain": False,
        "attachment": {"type": shape, "hookEvent": "PostToolUse", "toolUseID": call, **fields},
    }) + "\n").encode()


def writes(*calls):
    """Successful native writes, one response and one result row per call."""
    return b"".join(
        row(f"use-{call}", [{"type": "tool_use", "id": call, "name": "Write",
                             "input": {"file_path": f"/synthetic/{call}.json"}}],
            message_id=f"msg-{call}")
        + row(f"done-{call}", [{"type": "tool_result", "tool_use_id": call}], type="user")
        for call in calls
    )


def test_denied_writes_keep_the_native_denial_kind_apart_from_failures(tmp_path):
    path = tmp_path / "session.jsonl"
    failed = [{"type": "tool_result", "tool_use_id": "write", "is_error": True}]
    path.write_bytes(
        row("a", [{"type": "tool_use", "id": "write", "name": "Write"}])
        + row("denied", failed, type="user", toolDenialKind="permission-rule")
        + row("failed", failed, type="user")
        + row("done", [{"type": "tool_result", "tool_use_id": "write"}], type="user",
              toolDenialKind="permission-rule")
    )
    results = [o for o in read_claude_session(path).observations if o.kind == "tool_result"]
    assert [(o.failed, o.tool_denial) for o in results] == [
        (True, "permission-rule"), (True, None), (None, None),
    ]


def test_hook_receipts_distinguish_unavailable_unmatched_and_uninstrumented(tmp_path):
    managed = "python -m kestrel.integrations.command_hooks --mode record" + _CLAUDE_MARKER + "ab"
    path = tmp_path / "session.jsonl"

    def receipt(call, outcome, reason=None):
        stdout = json.dumps({"kestrel.monitor/v1": {"outcome": outcome, "reason": reason}})
        return attachment(call, "hook_success", exitCode=0, stdout=stdout, command=managed)

    path.write_bytes(
        writes("unmatched", "unavailable", "launch", "other", "unknown", "none")
        + receipt("unmatched", "no_matching_subject")
        + receipt("unavailable", "unavailable", "protocol_approval_mismatch")
        + attachment("launch", "hook_non_blocking_error", exitCode=127, stdout="", command=managed)
        + attachment("other", "hook_non_blocking_error", exitCode=1, stdout="", command="lint")
        + receipt("unknown", "a later outcome")
    )
    session = read_claude_session(path)
    checks = {o.tool_call_id: o for o in session.observations if o.kind == "verification"}
    assert {call: (o.monitor_outcome, o.monitor_reason) for call, o in checks.items()} == {
        "unmatched": ("no_matching_subject", None),
        "unavailable": ("unavailable", "protocol_approval_mismatch"),
        "launch": ("unavailable", "audit_launch_failed"),
        "unknown": ("unavailable", None),
    }
    assert all(o.audit is None and o.tool_result_id for o in checks.values())


def cost_state(total, output, *, session="sample", **fields):
    return (json.dumps({
        "type": "cost-state", "sessionId": session, "totalCostUSD": total,
        "hasUnknownModelCost": False, "modelUsage": {"model-a": {
            "inputTokens": 2, "outputTokens": output, "cacheReadInputTokens": 30,
            "cacheCreationInputTokens": 4, "costUSD": total}}, **fields,
    }) + "\n").encode()


def test_last_cumulative_cost_state_is_the_session_total_and_is_never_added(tmp_path):
    path = tmp_path / "session.jsonl"
    usage = {"input_tokens": 1, "output_tokens": 5, "cache_read_input_tokens": 0,
             "cache_creation_input_tokens": 0}
    turn = row("a", [], message={"usage": usage})
    path.write_bytes(turn + cost_state(0.1, 5) + cost_state(0.25, 9)
                     + cost_state(9, 9, session="copied-from-elsewhere"))
    session = read_claude_session(path)
    [total] = [o for o in session.observations if o.kind == "session_usage"]
    assert total.excluded_usage and total.record.line == 3
    assert total.usage.cost.amount == 0.25 and total.usage.cost.currency == "USD"
    assert total.usage.cost.kind == "estimate"
    assert total.usage.tokens.total == 45 and total.usage.completeness == "complete"
    totals = summarize_observations(session.observations)
    assert totals.tokens.total == 6 and totals.costs == []

    # A response saved after the last total, or an unpriced model, leaves it incomplete.
    path.write_bytes(turn + cost_state(0.1, 5) + row("b", [], message_id="msg_b"))
    [stale] = [o for o in read_claude_session(path).observations if o.kind == "session_usage"]
    assert stale.usage.completeness == "partial"
    path.write_bytes(turn + cost_state(0.1, 5, hasUnknownModelCost=True))
    [unpriced] = [o for o in read_claude_session(path).observations if o.kind == "session_usage"]
    assert unpriced.usage.completeness == "partial"
    path.write_bytes(turn + cost_state(None, 5))
    [missing] = [o for o in read_claude_session(path).observations if o.kind == "session_usage"]
    assert missing.usage.cost is None and missing.usage.tokens.total == 41


@pytest.mark.parametrize("changed", [
    {"totalCostUSD": {"amount": 0.2}, "modelUsage": [{"model": "model-a"}]},
    {"modelUsage": {"model-a": {"tokens": 41, "costUSD": 0.2}}},
    {"sessionId": None},
])
def test_unrecognized_cost_state_is_visibly_unavailable_and_keeps_the_session(tmp_path, changed):
    path = tmp_path / "session.jsonl"
    path.write_bytes(writes("a") + cost_state(0.1, 5) + cost_state(0.2, 5, **changed))
    session = read_claude_session(path)
    assert [o.kind for o in session.observations if o.tool_name] == ["tool_call", "tool_result"]
    [total] = [o for o in session.observations if o.kind == "session_usage"]
    # An earlier readable total is not presented as the current one.
    assert total.record.line == 4 and total.usage.tokens.total is None
    assert total.usage.completeness == "unknown"
    kept = "totalCostUSD" not in changed and "sessionId" not in changed
    assert (total.usage.cost is not None) is kept


def test_a_session_without_requests_has_a_zero_total(tmp_path):
    path = tmp_path / "session.jsonl"
    path.write_bytes(row("a", "hello", type="user") + cost_state(0, 0, modelUsage={}))
    [total] = [o for o in read_claude_session(path).observations if o.kind == "session_usage"]
    assert total.usage.tokens.total == 0 and total.usage.completeness == "complete"


def test_subagent_transcript_keeps_its_own_identity_and_parent_call(tmp_path):
    path = tmp_path / "sample" / "subagents" / "agent-a1.jsonl"
    path.parent.mkdir(parents=True)
    side = {"isSidechain": True, "agentId": "a1"}
    receipt = json.loads(attachment("w", "hook_success", exitCode=0, stdout=json.dumps(
        {"kestrel.monitor/v1": {"outcome": "no_matching_subject", "reason": None}})))
    path.write_bytes(
        row("p", "task", type="user", **side)
        + row("u", [{"type": "tool_use", "id": "w", "name": "Write",
                     "input": {"file_path": "/synthetic/out.json"}}], **side)
        + row("r", [{"type": "tool_result", "tool_use_id": "w"}], type="user", **side)
        + (json.dumps({**receipt, **side}) + "\n").encode()
        + row("x", [], message_id="foreign", isSidechain=True, agentId="other")
    )
    session = read_claude_session(path)
    assert session.session_id == "sample/agent-a1"
    assert (session.parent_session_id, session.parent_tool_call_id) == ("sample", None)
    assert [o.kind for o in session.observations] == [
        "user", "tool_call", "assistant", "tool_result", "user", "verification"]
    meta = path.with_suffix(".meta.json")
    meta.write_text(json.dumps({"agentType": "Explore", "toolUseId": "launch"}))
    linked = read_claude_session(path)
    assert (linked.parent_session_id, linked.parent_tool_call_id) == ("sample", "launch")
    assert linked.label == "Explore subagent"
    meta.write_text(json.dumps({"toolUseId": "launch", "parentAgentId": "a0"}))
    assert read_claude_session(path).parent_session_id == "sample/agent-a0"
    meta.write_text("{")
    assert read_claude_session(path).parent_tool_call_id is None


def notebook_project(root):
    (root / "kestrel.verify.json").write_text(json.dumps({
        "schema_version": "kestrel.verification_project/v1", "objective": "Synthetic notebook.",
        "protocol": {"id": "notebook", "version": 1, "requirements": [
            {"id": "same", "obligation": "Match.", "applies_to": "result",
             "verifier": "numeric_reproduction/v1", "level": "required"}]},
        "subjects": [{"id": "result", "kind": "result", "evidence": {
            "reported": "analysis.ipynb", "reproduced": "b.json", "metrics": "metrics.json"}}],
    }))
    return root / "kestrel.verify.json"


def test_notebook_edits_are_audited_and_named(tmp_path):
    project = notebook_project(tmp_path)
    event = {"session_id": "s", "hook_event_name": "PostToolUse", "tool_name": "NotebookEdit",
             "tool_use_id": "n", "cwd": str(tmp_path),
             "tool_input": {"notebook_path": str(tmp_path / "analysis.ipynb"), "new_source": "1"}}
    observation, response = feedback_hook(
        json.dumps(event).encode(), project, harness="claude-code", require_project_cwd=True)
    assert observation.monitor_outcome == "checked" and response == {}
    assert observation.audit.changed_path == "analysis.ipynb"

    path = tmp_path / "session.jsonl"
    stdout = json.dumps({"kestrel.audit/v1": observation.audit.model_dump(mode="json")})
    path.write_bytes(
        row("a", [{"type": "tool_use", "id": "n", "name": "NotebookEdit",
                   "input": {"notebook_path": "/synthetic/analysis.ipynb"}}])
        + row("b", [{"type": "tool_result", "tool_use_id": "n"}], type="user")
        + attachment("n", "hook_success", exitCode=0, stdout=stdout)
    )
    [result, check] = [o for o in read_claude_session(path).observations
                       if o.kind in {"tool_result", "verification"}]
    assert result.workspace_path == result.tool_path == "analysis.ipynb"
    assert check.tool_result_id == result.id and check.monitor_outcome == "checked"


@pytest.mark.parametrize("mode", ["record", "advisory"])
def test_slow_audit_reports_itself_before_the_harness_timeout(tmp_path, mode):
    project = notebook_project(tmp_path)
    slow = tmp_path / "slow"
    slow.mkdir()
    (slow / "sitecustomize.py").write_text(
        "import time, kestrel.verification as v\nv.audit = lambda *a, **k: time.sleep(30)\n")
    event = {"session_id": "s", "hook_event_name": "PostToolUse", "tool_name": "Write",
             "tool_use_id": "w", "cwd": str(tmp_path),
             "tool_input": {"file_path": str(tmp_path / "b.json")}}
    start = time.monotonic()
    done = subprocess.run(
        [sys.executable, "-m", "kestrel.integrations.command_hooks", "--harness", "claude-code",
         "--project", str(project), "--mode", mode],
        input=json.dumps(event), text=True, capture_output=True, timeout=20,
        env={**os.environ, "PYTHONPATH": str(slow)},
    )
    assert done.returncode == 0 and time.monotonic() - start < 5
    response = json.loads(done.stdout)
    assert response["kestrel.monitor/v1"] == {
        "outcome": "unavailable", "reason": "audit_interrupted"}
    assert ("hookSpecificOutput" in response) is (mode == "advisory")
