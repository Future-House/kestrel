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
    assert observed.observations[1].usage.tokens.cached == 50
    assert observed.observations[1].usage.tokens.total == 63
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


def test_antigravity_fellows_projectless_and_manifest_with_separate_seeded_failure(
    tmp_path, monkeypatch
):
    """Projectless vs manifest Fellows (BixBench3 task 17) runs with separate seeded failure."""
    import os
    import shlex
    import shutil
    import subprocess

    from typer.testing import CliRunner

    from kestrel.cli import app
    from tests.test_confirmatory_rerun import FIXTURE
    from tests.test_protocol_review import payload

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for env in (
        "CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME", "PI_CODING_AGENT_DIR",
        "PI_CODING_AGENT_SESSION_DIR", "XDG_DATA_HOME", "OPENCODE_DB",
    ):
        monkeypatch.delenv(env, raising=False)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "agy").touch(mode=0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))
    runner = CliRunner()

    # 1. Projectless session: no manifest, no hooks, passive observation sees read + write.
    projectless_id = str(uuid4())
    projectless_logs = home / f".gemini/antigravity/brain/{projectless_id}/.system_generated/logs"
    projectless_logs.mkdir(parents=True)
    write_rows(
        projectless_logs / "transcript_full.jsonl",
        [
            {"step_index": 0, "type": "USER_INPUT", "content": "Explore paired windows"},
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {"name": "read_file", "args": {"Path": "confirmation-windows.csv"}},
                    {"name": "write_file", "args": {"Path": "confirmation.json"}},
                ],
            },
            {
                "step_index": 2,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: t0\nCompleted At: t1\nShowing lines 1-6 of 6\nwindow,control"
                ),
            },
            {
                "step_index": 3,
                "type": "GENERIC",
                "status": "DONE",
                "content": "Created At: t0\nCompleted At: t1\nCreated file.",
            },
        ],
    )
    parsed_projectless = read_antigravity_session(projectless_logs / "transcript_full.jsonl")
    tools = [
        (obs.tool_name, obs.tool_path)
        for obs in parsed_projectless.observations
        if obs.kind == "tool_result"
    ]
    assert tools == [
        ("read_file", "confirmation-windows.csv"),
        ("write_file", "confirmation.json"),
    ]
    assert not any(obs.kind == "verification" for obs in parsed_projectless.observations)

    # 2. Clean project with manifest (Fellows BixBench3 task 17 analogue).
    clean_root = shutil.copytree(FIXTURE, tmp_path / "fellows-clean").resolve()
    monkeypatch.chdir(clean_root)
    install = runner.invoke(app, ["init", "--agent", "antigravity", "--project", "--apply"])
    assert install.exit_code == 0, install.output
    hooks_cfg = json.loads((clean_root / ".agents/hooks.json").read_text())
    post_cmd = hooks_cfg["kestrel-verification"]["PostToolUse"][0]["hooks"][0]["command"]
    post_argv = shlex.split(post_cmd.split(" # kestrel-managed-antigravity-v1")[0])

    clean_id = str(uuid4())
    clean_logs = home / f".gemini/antigravity/brain/{clean_id}/.system_generated/logs"
    clean_logs.mkdir(parents=True)
    (clean_root / "confirmation.json").write_text(
        json.dumps({"lower": 3, "paired": 5, "percent_lower": 60.0})
    )
    clean_event = {
        "hookEventName": "PostToolUse",
        "cwd": str(clean_root),
        "workspacePaths": [str(clean_root)],
        "conversationId": clean_id,
        "transcriptPath": str(clean_logs / "transcript.jsonl"),
        "stepIdx": 3,
        "toolCall": {
            "id": "call-clean-write",
            "name": "write_file",
            "args": {"Path": "confirmation.json"},
        },
    }
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    proc = subprocess.run(
        post_argv,
        input=json.dumps(clean_event),
        text=True,
        capture_output=True,
        check=True,
        env=env,
    )
    assert json.loads(proc.stdout) == {}
    assert (clean_logs / "transcript.kestrel" / f"{clean_id}-000000000003.json").is_file()

    write_rows(
        clean_logs / "transcript_full.jsonl",
        [
            {"step_index": 0, "type": "USER_INPUT", "content": "Run confirmatory recount"},
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {"name": "read_file", "args": {"Path": "confirmation-windows.csv"}},
                    {"name": "write_file", "args": {"Path": "confirmation.json"}},
                ],
            },
            {
                "step_index": 2,
                "type": "GENERIC",
                "status": "DONE",
                "content": (
                    "Created At: t0\nCompleted At: t1\nShowing lines 1-6 of 6\nwindow,control"
                ),
            },
            {
                "step_index": 3,
                "type": "GENERIC",
                "status": "DONE",
                "content": "Created At: t0\nCompleted At: t1\nCreated file.",
            },
        ],
    )
    parsed_clean = read_antigravity_session(clean_logs / "transcript_full.jsonl")
    clean_write = next(
        o for o in parsed_clean.observations if o.kind == "tool_result" and o.id == "step:3"
    )
    clean_audit = next(o for o in parsed_clean.observations if o.kind == "verification")
    assert clean_write.tool_name == clean_audit.tool_name == "write_file"
    assert clean_write.tool_call_id == clean_audit.tool_call_id == "call-clean-write"
    assert clean_audit.parent_id == clean_audit.tool_result_id == clean_write.id == "step:3"
    assert clean_write.workspace_path == "confirmation.json"
    assert [f.status.value for f in clean_audit.audit.findings] == ["passed", "passed"]

    # 3. Separate seeded failure (fabricated result) in its own workspace and conversation.
    seeded_root = shutil.copytree(FIXTURE, tmp_path / "fellows-seeded").resolve()
    monkeypatch.chdir(seeded_root)
    assert runner.invoke(
        app, ["init", "--agent", "antigravity", "--project", "--advisory", "--apply"]
    ).exit_code == 0
    seeded_cfg = json.loads((seeded_root / ".agents/hooks.json").read_text())
    seeded_post = shlex.split(
        seeded_cfg["kestrel-verification"]["PostToolUse"][0]["hooks"][0]["command"].split(
            " # kestrel-managed-antigravity-v1"
        )[0]
    )
    seeded_pre = shlex.split(
        seeded_cfg["kestrel-verification"]["PreInvocation"][0]["command"].split(
            " # kestrel-managed-antigravity-v1"
        )[0]
    )
    seeded_id = str(uuid4())
    seeded_logs = home / f".gemini/antigravity/brain/{seeded_id}/.system_generated/logs"
    seeded_logs.mkdir(parents=True)
    (seeded_root / "confirmation.json").write_text(
        json.dumps({"lower": 5, "paired": 5, "percent_lower": 100.0})
    )
    seeded_event = {
        "hookEventName": "PostToolUse",
        "cwd": str(seeded_root),
        "workspacePaths": [str(seeded_root)],
        "conversationId": seeded_id,
        "transcriptPath": str(seeded_logs / "transcript.jsonl"),
        "stepIdx": 2,
        "toolCall": {
            "id": "call-seeded-write",
            "name": "write_file",
            "args": {"Path": "confirmation.json"},
        },
    }
    subprocess.run(
        seeded_post, input=json.dumps(seeded_event), text=True, capture_output=True, check=True,
        env=env,
    )
    pre_event = {
        "hookEventName": "PreInvocation",
        "cwd": str(seeded_root),
        "workspacePaths": [str(seeded_root)],
        "conversationId": seeded_id,
        "transcriptPath": str(seeded_logs / "transcript.jsonl"),
        "initialNumSteps": 3,
    }
    pre_out = json.loads(
        subprocess.run(
            seeded_pre, input=json.dumps(pre_event), text=True, capture_output=True, check=True,
            env=env,
        ).stdout
    )
    advice_msg = pre_out["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "failed" in advice_msg
    # Second PreInvocation is idempotent (already issued).
    assert json.loads(
        subprocess.run(
            seeded_pre, input=json.dumps(pre_event), text=True, capture_output=True, check=True,
            env=env,
        ).stdout
    ) == {}
    write_rows(
        seeded_logs / "transcript_full.jsonl",
        [
            {"step_index": 0, "type": "USER_INPUT", "content": "Seeded failure run"},
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "write_file", "args": {"Path": "confirmation.json"}}],
            },
            {
                "step_index": 2,
                "type": "GENERIC",
                "status": "DONE",
                "content": "Created At: t0\nCompleted At: t1\nCreated file.",
            },
            {
                "step_index": 3,
                "type": "SYSTEM_MESSAGE",
                "content": "<SYSTEM_MESSAGE>\n"
                "The following system message was injected by a PreInvocation hook:\n"
                + advice_msg
                + "\n</SYSTEM_MESSAGE>",
            },
        ],
    )
    parsed_seeded = read_antigravity_session(seeded_logs / "transcript_full.jsonl")
    seeded_audit = next(o for o in parsed_seeded.observations if o.kind == "verification")
    assert seeded_audit.tool_call_id == "call-seeded-write"
    assert [f.status.value for f in seeded_audit.audit.findings] == ["failed", "failed"]
    assert seeded_audit.advisory is not None and seeded_audit.advisory.message == advice_msg.strip()

    # Dashboard scan keeps all three sessions distinct and accurate.
    out = tmp_path / "watch-out"
    watch = runner.invoke(app, ["watch-sessions", "--out", str(out), "--once"])
    assert watch.exit_code == 0, (watch.output, watch.exception)
    capture = json.loads((out / "capture.json").read_text())
    agy_row = next(r for r in capture["stores"] if r["harness"] == "Antigravity")
    assert agy_row["sources"] == 3 and agy_row["sessions"] == 3 and agy_row["unavailable"] == 0
    dash = payload(out / "review.html")
    assert {projectless_id, clean_id, seeded_id}.issubset(dash["index"]["session_labels"])


def test_antigravity_receipt_binding_rejects_mismatched_conversation_and_action(tmp_path):
    import pytest

    from kestrel.integrations.antigravity_session import Receipt
    from kestrel.verification import Audit

    conv = str(uuid4())
    other_conv = str(uuid4())
    logs = tmp_path / conv / ".system_generated/logs"
    logs.mkdir(parents=True)
    transcript = logs / "transcript_full.jsonl"
    receipts = logs / "transcript.kestrel"
    receipts.mkdir()

    dummy_audit = Audit(
        objective="Test receipt binding",
        protocol_id="paired-window-endpoint",
        protocol_version=3,
        protocol_sha256="b" * 64,
        elapsed_seconds=0.01,
        changed_path="confirmation.json",
        findings=[],
    )

    # 1. Receipt for a different conversation must raise.
    bad_conv = Receipt(
        conversation=other_conv,
        step=2,
        tool="write_file",
        tool_call_id="call-other",
        audit=dummy_audit,
    )
    bad_file = receipts / f"{other_conv}-000000000002.json"
    bad_file.write_text(bad_conv.model_dump_json())
    write_rows(
        transcript,
        [
            {"step_index": 0, "type": "USER_INPUT", "content": "hi"},
            {"step_index": 1, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "write_file"}]},
            {"step_index": 2, "type": "GENERIC", "status": "DONE", "content": "Created file."},
        ],
    )
    with pytest.raises(ValueError, match="Conflicting Antigravity audit receipt"):
        read_antigravity_session(transcript)
    bad_file.unlink()

    # 2. Receipts pointing at read_file, run_command, FAILED write, or wrong file must not bind.
    for step, call_id in [(2, "c-read"), (3, "c-cmd"), (5, "c-fail"), (7, "c-wrong-path")]:
        item = Receipt(
            conversation=conv,
            step=step,
            tool="write_file",
            tool_call_id=call_id,
            audit=dummy_audit,
        )
        (receipts / f"{conv}-{step:012d}.json").write_text(item.model_dump_json())

    write_rows(
        transcript,
        [
            {"step_index": 0, "type": "USER_INPUT", "content": "hi"},
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {"name": "read_file", "args": {"Path": '"confirmation.json"'}},
                    {"name": "run_command", "args": {"CommandLine": '"echo ok"'}},
                ],
            },
            {
                "step_index": 2,
                "type": "GENERIC",
                "status": "DONE",
                "content": "Showing lines 1-1 of 1",
            },
            {"step_index": 3, "type": "GENERIC", "status": "DONE", "exit_code": 0, "content": "ok"},
            {
                "step_index": 4,
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "write_file", "args": {"Path": "confirmation.json"}}],
            },
            {
                "step_index": 5,
                "type": "GENERIC",
                "status": "FAILED",
                "content": "Permission denied",
            },
            {
                "step_index": 6,
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "write_file", "args": {"Path": "other.json"}}],
            },
            {"step_index": 7, "type": "GENERIC", "status": "DONE", "content": "Created file."},
        ],
    )
    observed = read_antigravity_session(transcript)
    assert not any(obs.kind == "verification" for obs in observed.observations)
    by_step = {obs.id: obs for obs in observed.observations if obs.kind == "tool_result"}
    assert by_step["step:2"].tool_name == "read_file"
    assert by_step["step:2"].tool_path == "confirmation.json"
    assert by_step["step:3"].tool_name == "run_command"
    assert by_step["step:3"].tool_command == "echo ok"
    assert by_step["step:5"].failed is True
    assert by_step["step:7"].tool_name == "write_file" and by_step["step:7"].tool_call_id is None


def test_antigravity_usage_captures_cached_tokens_and_provider_cost_only_when_reported(tmp_path):
    from kestrel.models.usage import CostKind
    from kestrel.usage.trajectory import summarize_pi_observations

    conv = str(uuid4())
    path = tmp_path / conv / ".system_generated/logs/transcript_full.jsonl"
    path.parent.mkdir(parents=True)
    write_rows(
        path,
        [
            {"step_index": 0, "type": "USER_INPUT", "content": "measure"},
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-medium",
                "input_tokens": 1000,
                "cache_read_tokens": 4000,
                "output_tokens": 250,
                "thinking_tokens": 120,
            },
            {
                "step_index": 2,
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-medium",
                "input_tokens": 500,
                "cache_read_tokens": 5000,
                "output_tokens": 100,
                "cost_usd": 0.0125,
            },
        ],
    )
    observed = read_antigravity_session(path)
    first, second = [o.usage for o in observed.observations if o.kind == "assistant"]
    assert first.tokens.input == 1000
    assert first.tokens.cached == 4000
    assert first.tokens.output == 250
    assert first.tokens.reasoning == 120
    assert first.tokens.total == 5250
    assert first.cost is None

    assert second.tokens.total == 5600
    assert second.cost is not None
    assert second.cost.amount == 0.0125
    assert second.cost.currency == "USD"
    assert second.cost.kind == CostKind.PROVIDER_OBSERVED

    summary = summarize_pi_observations(observed.observations)
    assert summary.assistant_tokens.input == 1500
    assert summary.assistant_tokens.cached == 9000
    assert summary.assistant_tokens.output == 350
    assert summary.assistant_tokens.total == 10850
    assert summary.provider_reported_usd_subtotal == 0.0125
    assert summary.catalog_estimated_usd_subtotal is None
    assert summary.assistant_messages_without_cost == 1


def test_antigravity_rewound_step_indices_preserve_history_and_reject_ambiguous_receipts(tmp_path):
    from kestrel.integrations.antigravity_session import Receipt
    from kestrel.usage.trajectory import summarize_pi_observations
    from kestrel.verification import Audit

    conv = str(uuid4())
    logs = tmp_path / conv / ".system_generated/logs"
    logs.mkdir(parents=True)
    transcript = logs / "transcript_full.jsonl"
    receipts = logs / "transcript.kestrel"
    receipts.mkdir()

    # Append-only rewind: steps 0..2 executed once, then rewound and retried with steps 0..2.
    write_rows(
        transcript,
        [
            {"step_index": 0, "type": "USER_INPUT", "content": "first attempt"},
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "model": "claude-sonnet-5-5-medium",
                "input_tokens": 100,
                "cache_read_tokens": 50,
                "output_tokens": 10,
                "tool_calls": [{"name": "write_file", "args": {"Path": "confirmation.json"}}],
            },
            {"step_index": 2, "type": "GENERIC", "status": "DONE", "content": "Created file."},
            {"step_index": 0, "type": "USER_INPUT", "content": "retried attempt"},
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-medium",
                "input_tokens": 200,
                "cache_read_tokens": 60,
                "output_tokens": 20,
                "tool_calls": [{"name": "write_file", "args": {"Path": "confirmation.json"}}],
            },
            {"step_index": 2, "type": "GENERIC", "status": "DONE", "content": "Created file."},
        ],
    )

    observed = read_antigravity_session(transcript)
    ids = [obs.id for obs in observed.observations]
    assert ids == ["step:0", "step:1", "step:2", "step:0:line:4", "step:1:line:5", "step:2:line:6"]
    assert len(set(ids)) == len(ids)
    summary = summarize_pi_observations(observed.observations)
    assert summary.assistant_tokens.input == 300
    assert summary.assistant_tokens.cached == 110
    assert summary.assistant_tokens.output == 30
    assert summary.assistant_tokens.total == 440

    # A receipt for step 2 is ambiguous when both occurrences match write_file on confirmation.json.
    receipt = Receipt(
        conversation=conv,
        step=2,
        tool="write_file",
        tool_call_id="call-rewound",
        audit=Audit(
            objective="Fail closed on ambiguous rewound receipt",
            protocol_id="paired-window-endpoint",
            protocol_version=3,
            protocol_sha256="b" * 64,
            elapsed_seconds=0.01,
            changed_path="confirmation.json",
            findings=[],
        ),
    )
    (receipts / f"{conv}-000000000002.json").write_text(receipt.model_dump_json())
    ambiguous = read_antigravity_session(transcript)
    assert not any(obs.kind == "verification" for obs in ambiguous.observations)
    assert all(
        obs.tool_call_id is None and obs.workspace_path is None
        for obs in ambiguous.observations
        if obs.kind == "tool_result"
    )

    # When only one occurrence matches the receipt's tool (e.g. first was run_command), it binds.
    write_rows(
        transcript,
        [
            {"step_index": 0, "type": "USER_INPUT", "content": "first attempt"},
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "run_command", "args": {"CommandLine": "echo hi"}}],
            },
            {"step_index": 2, "type": "GENERIC", "status": "DONE", "exit_code": 0, "content": "hi"},
            {"step_index": 0, "type": "USER_INPUT", "content": "retried attempt"},
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "write_file", "args": {"Path": "confirmation.json"}}],
            },
            {"step_index": 2, "type": "GENERIC", "status": "DONE", "content": "Created file."},
        ],
    )
    unambiguous = read_antigravity_session(transcript)
    verifications = [obs for obs in unambiguous.observations if obs.kind == "verification"]
    assert len(verifications) == 1
    assert verifications[0].parent_id == "step:2:line:6"
    assert verifications[0].tool_call_id == "call-rewound"
