"""Saved harness fixtures for the synthetic Fellows paired-window handoff."""

import json
import sqlite3
from contextlib import closing
from uuid import uuid4

from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.integrations import session_watch
from kestrel.integrations.claude_session import read_claude_session
from kestrel.integrations.codex_session import read_codex_session
from tests.test_claude_session import cost_state, row
from tests.test_codex_session import HEADER, record
from tests.test_protocol_review import payload

WORKSPACE = "synthetic-fellows-paired-window"
PRIVATE_TEXT = "synthetic unsaved-content sentinel"


def write_rows(path, *rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


def desktop_rollout(path, session, cwd, *, alias=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    header = json.loads(HEADER)["payload"]
    header.update(id=session, session_id=alias or session, cwd=str(cwd),
                  cli_version="0.180.0-alpha.5.1", originator="Codex Desktop")
    path.write_bytes(
        record("session_meta", **header)
        + record("event_msg", type="item_completed", thread_id=session, item={
            "type": "UserMessage", "id": "request", "content": [{"text": PRIVATE_TEXT}],
        })
        + record("event_msg", type="item_completed", thread_id=session, item={
            "type": "McpToolCall", "id": "read", "tool": "inspect_table",
            "status": "completed", "arguments": {"query": PRIVATE_TEXT},
        })
        + record("event_msg", type="item_completed", thread_id=session, item={
            "type": "AgentMessage", "id": "paired-window-summary", "content": PRIVATE_TEXT,
        })
    )


def test_watch_reviews_six_harnesses_without_project_approval(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for env in (
        "CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME", "PI_CODING_AGENT_DIR",
        "PI_CODING_AGENT_SESSION_DIR", "XDG_DATA_HOME", "OPENCODE_DB",
    ):
        monkeypatch.delenv(env, raising=False)
    workspace = tmp_path / WORKSPACE
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    codex = tmp_path / ".codex/sessions/day/rollout-paired.jsonl"
    desktop_rollout(codex, "projectless", workspace)
    claude = tmp_path / ".claude/projects/paired/claude.jsonl"
    claude.parent.mkdir(parents=True)
    claude.write_bytes(row("first", [{"type": "text", "text": PRIVATE_TEXT}],
                           session="claude", cwd=str(workspace), type="user"))
    write_rows(
        tmp_path / ".pi/agent/sessions/paired/pi.jsonl",
        {"type": "session", "version": 3, "id": "pi", "cwd": str(workspace)},
        {"type": "message", "id": "user", "parentId": None,
         "message": {"role": "user", "content": PRIVATE_TEXT}},
    )
    write_rows(
        tmp_path / ".gemini/tmp/paired/chats/session-paired.jsonl",
        {"sessionId": "gemini", "kind": "main", "projectHash": "synthetic"},
        {"type": "user", "id": "user", "content": PRIVATE_TEXT},
    )
    antigravity_id = str(uuid4())
    write_rows(
        tmp_path / f".gemini/antigravity/brain/{antigravity_id}/.system_generated/logs"
        "/transcript_full.jsonl",
        {"step_index": 1, "type": "USER_INPUT", "content": PRIVATE_TEXT},
    )
    db = tmp_path / ".local/share/opencode/opencode.db"
    db.parent.mkdir(parents=True)
    with closing(sqlite3.connect(db)) as connection, connection:
        connection.executescript("""
            CREATE TABLE session_v2(id, directory, parent_id, fork_session_id);
            CREATE TABLE session_message(id, session_id, type, time_created);
            CREATE TABLE session_part(message_id, session_id, ordinal, type, time_created, data);
            INSERT INTO session_message VALUES ('request', 'opencode', 'user', 1000);
        """)
        connection.execute("INSERT INTO session_v2 VALUES ('opencode', ?, NULL, NULL)",
                           (str(workspace),))
        connection.execute(
            "INSERT INTO session_part VALUES ('work', 'opencode', 0, 'tool', 1001, ?)",
            (json.dumps({"tool": "read", "state": {"status": "completed"},
                         "content": PRIVATE_TEXT}),),
        )
    before = {file: file.read_bytes()
              for file in tmp_path.rglob("*") if file.is_file()}
    out = tmp_path / "observation"
    result = CliRunner().invoke(app, ["watch-sessions", "--out", str(out), "--once"])
    assert result.exit_code == 0, (result.output, result.exception)
    dashboard = payload(out / "review.html")
    rows = dashboard["capture"]["stores"]
    assert len(rows) == 6 and all(item["sessions"] == 1 for item in rows)
    assert all(item["unavailable"] == 0 for item in rows)
    assert "projectless" in dashboard["index"]["session_labels"]
    assert dashboard["raw"] == {}
    assert PRIVATE_TEXT not in (out / "review.html").read_text()
    assert not (workspace / "kestrel.verify.json").exists()
    assert all(file.read_bytes() == original for file, original in before.items())


def test_codex_desktop_alias_requires_the_native_rollout_filename(tmp_path):
    identity, alias = str(uuid4()), str(uuid4())
    path = tmp_path / f"rollout-paired-{identity}.jsonl"
    desktop_rollout(path, identity, tmp_path, alias=alias)
    observed = read_codex_session(path)
    assert observed.session_id == identity and observed.has_parent_session
    assert [obs.kind for obs in observed.observations] == [
        "user", "tool_result", "assistant_message",
    ]


def test_refresh_updates_appended_turn_and_preserves_prior_on_read_error(tmp_path):
    workspace = tmp_path / WORKSPACE
    path = tmp_path / "rollout-paired.jsonl"
    desktop_rollout(path, "paired", workspace)
    store = session_watch.Store("Codex", tmp_path, "rollout-*.jsonl", read_codex_session)
    sessions, _, cache = session_watch.refresh([store], {})
    assert len(sessions[0].observations) == 3
    with path.open("ab") as stream:
        stream.write(record("event_msg", type="item_completed", thread_id="paired", item={
            "type": "AgentMessage", "id": "final", "content": PRIVATE_TEXT,
        }))
    sessions, _, cache = session_watch.refresh([store], cache)
    assert len(sessions[0].observations) == 4
    path.write_text("{}\n")
    sessions, coverage, _ = session_watch.refresh([store], cache)
    assert len(sessions[0].observations) == 4
    assert coverage["stores"][0]["unavailable"] == 1



def test_codex_archive_copy_keeps_verified_longest_snapshot(tmp_path):
    path = tmp_path / "rollout-paired.jsonl"
    archive = tmp_path / "rollout-archived-paired.jsonl"
    desktop_rollout(path, "paired", tmp_path)
    archive.write_bytes(path.read_bytes())
    with path.open("ab") as stream:
        stream.write(record("event_msg", type="item_completed", thread_id="paired", item={
            "type": "AgentMessage", "id": "file-delivery", "content": PRIVATE_TEXT,
        }))
    store = session_watch.Store("Codex", tmp_path, "rollout-*.jsonl", read_codex_session)
    sessions, coverage, _ = session_watch.refresh([store], {})
    assert len(sessions) == 1 and sessions[0].source_path == str(path)
    assert coverage["unavailable"] == []


def test_claude_session_cost_keeps_recent_sessions_first(tmp_path):
    store = session_watch.Store("Claude Code", tmp_path, "*.jsonl", read_claude_session)
    for name, day in (("older", "2026-12-01"), ("newer", "2026-12-02")):
        (tmp_path / f"{name}.jsonl").write_bytes(
            row(name, [], session=name, timestamp=f"{day}T00:00:00Z")
            + (cost_state(0.5, 1, session=name) if name == "newer" else b"")
        )
    sessions, _, _ = session_watch.refresh([store], {})
    assert [session.session_id for session in sessions] == ["newer", "older"]
    assert sessions[0].observations[-1].usage.cost.amount == 0.5


def test_watch_links_nested_subagents_without_adding_their_tokens(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    usage = {"input_tokens": 1, "output_tokens": 5, "cache_read_input_tokens": 0,
             "cache_creation_input_tokens": 0}
    root = tmp_path / "claude/projects/study/sample.jsonl"

    def transcript(path, call, **side):
        path.parent.mkdir(parents=True, exist_ok=True)
        name = path.stem
        path.write_bytes(
            row(f"{name}-use", [{"type": "tool_use", "id": call, "name": "Agent"}],
                message_id=f"{name}-response", message={"usage": usage}, **side)
            + row(f"{name}-done", [{"type": "tool_result", "tool_use_id": call}],
                  type="user", **side))

    transcript(root, "launch-outer")
    with root.open("ab") as stream:
        stream.write(cost_state(0.1, 5))
    agents = root.with_suffix("") / "subagents"
    for agent, call, meta in (
        ("outer", "launch-inner", {"toolUseId": "launch-outer", "agentType": "Explore"}),
        ("inner", "unused", {"toolUseId": "launch-inner", "parentAgentId": "outer"}),
        ("orphan", "unused", {}),
    ):
        path = agents / f"agent-{agent}.jsonl"
        transcript(path, call, isSidechain=True, agentId=agent)
        path.with_suffix(".meta.json").write_text(json.dumps(meta))

    result = CliRunner().invoke(app, ["watch-sessions", "--out", str(tmp_path / "out"), "--once"])
    assert result.exit_code == 0, result.output
    report = payload(tmp_path / "out/review.html")
    workers = {item["child_session_id"]: item["parent"] for item in report["index"]["workers"]}
    assert workers == {
        "sample/agent-outer": {"session_id": "sample", "observation_id": "block:sample-done:0"},
        "sample/agent-inner": {"session_id": "sample/agent-outer",
                               "observation_id": "block:agent-outer-done:0"},
    }
    assert report["index"]["session_labels"]["sample/agent-outer"] == "Explore subagent (outer)"
    parents = {item["session_id"]: item.get("parent_session_id")
               for item in report["record"]["sources"]}
    assert parents["sample/agent-orphan"] == "sample" and parents["sample"] is None
    tokens = {item["session_id"]: item["summary"]["assistant_tokens"]["total"]
              for item in report["record"]["summaries"]}
    assert set(tokens.values()) == {6} and len(tokens) == 4
    [store] = [item for item in report["capture"]["stores"] if item["harness"] == "Claude Code"]
    assert (store["sources"], store["sessions"], store["unavailable"]) == (4, 1, 0)
    assert "1 saved sessions" in result.output


def test_antigravity_alternate_transcript_copies_cannot_inflate_coverage(tmp_path):
    from kestrel.integrations.antigravity_session import Receipt, read_antigravity_session
    from kestrel.verification import Audit

    primary = "00000000-0000-4000-8000-000000000001"
    duplicate = "ffffffff-ffff-4fff-8fff-ffffffffffff"
    primary_logs = tmp_path / primary / ".system_generated/logs"
    duplicate_logs = tmp_path / duplicate / ".system_generated/logs"
    rows = [
        {"step_index": 0, "type": "USER_INPUT", "content": PRIVATE_TEXT},
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "tool_calls": [{"name": "write_file", "args": {"Path": "confirmation.json"}}],
        },
        {"step_index": 2, "type": "GENERIC", "status": "DONE", "content": "Created file."},
    ]
    full_path = primary_logs / "transcript_full.jsonl"
    write_rows(full_path, *rows)
    # 1. Compact transcript.jsonl alongside transcript_full.jsonl (truncated content).
    write_rows(
        primary_logs / "transcript.jsonl",
        {"step_index": 0, "type": "USER_INPUT", "content": "truncated"},
    )
    # 2. Renamed alternate copy in the same logs directory.
    write_rows(primary_logs / "transcript_copy.jsonl", *rows)
    # 3. Byte-identical copy placed under a second UUID directory.
    write_rows(duplicate_logs / "transcript_full.jsonl", *rows)

    store = session_watch.Store(
        "Antigravity", tmp_path, "*/.system_generated/logs/transcript*.jsonl",
        read_antigravity_session,
    )
    sessions, coverage, cache = session_watch.refresh([store], {})
    row = coverage["stores"][0]
    assert len(sessions) == 1
    assert row["sessions"] == 1
    assert row["observations"] == 3
    assert row["unavailable"] == 1
    assert coverage["unavailable"][0]["reason"] == "duplicate transcript copy"

    # Adding a new receipt in transcript.kestrel invalidates the cache and refreshes verification.
    receipts = primary_logs / "transcript.kestrel"
    receipts.mkdir()
    receipt = Receipt(
        conversation=primary,
        step=2,
        tool="write_file",
        tool_call_id="call-refresh",
        audit=Audit(
            objective="Test cache invalidation",
            protocol_id="paired-window-endpoint",
            protocol_version=3,
            protocol_sha256="b" * 64,
            elapsed_seconds=0.01,
            changed_path="confirmation.json",
            findings=[],
        ),
    )
    (receipts / f"{primary}-000000000002.json").write_text(receipt.model_dump_json())
    refreshed, _, _ = session_watch.refresh([store], cache)
    assert len(refreshed) == 1
    assert any(obs.kind == "verification" and obs.tool_call_id == "call-refresh"
               for obs in refreshed[0].observations)


def test_antigravity_cross_store_roots_and_deduplication(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for env in (
        "CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME", "PI_CODING_AGENT_DIR",
        "PI_CODING_AGENT_SESSION_DIR", "XDG_DATA_HOME", "OPENCODE_DB",
    ):
        monkeypatch.delenv(env, raising=False)

    roots = [
        store.root for store in session_watch.local_stores() if store.harness == "Antigravity"
    ]
    assert roots == [
        tmp_path / ".gemini/antigravity/brain",
        tmp_path / ".gemini/antigravity-cli/brain",
        tmp_path / ".gemini/antigravity-ide/brain",
    ]

    app_id = str(uuid4())
    cli_dup_id = str(uuid4())
    ide_id = str(uuid4())
    shared_rows = [
        {"step_index": 0, "type": "USER_INPUT", "content": PRIVATE_TEXT},
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "tool_calls": [{"name": "write_file", "args": {"Path": "out.json"}}],
        },
        {"step_index": 2, "type": "GENERIC", "status": "DONE", "content": "Created file."},
    ]
    ide_rows = [
        {"step_index": 0, "type": "USER_INPUT", "content": "ide session"},
    ]
    app_logs = tmp_path / f".gemini/antigravity/brain/{app_id}/.system_generated/logs"
    write_rows(app_logs / "transcript_full.jsonl", *shared_rows)
    write_rows(app_logs / "transcript.jsonl", {"step_index": 0, "type": "USER_INPUT"})
    write_rows(app_logs / "transcript_copy.jsonl", *shared_rows)
    write_rows(
        tmp_path / f".gemini/antigravity-cli/brain/{cli_dup_id}/.system_generated/logs"
        "/transcript_full.jsonl",
        *shared_rows,
    )
    write_rows(
        tmp_path / f".gemini/antigravity-ide/brain/{ide_id}/.system_generated/logs"
        "/transcript_full.jsonl",
        *ide_rows,
    )

    out = tmp_path / "out"
    result = CliRunner().invoke(app, ["watch-sessions", "--out", str(out), "--once"])
    assert result.exit_code == 0, (result.output, result.exception)
    capture = json.loads((out / "capture.json").read_text())
    agy_row = next(item for item in capture["stores"] if item["harness"] == "Antigravity")
    assert agy_row["stores_found"] == 3
    assert agy_row["sources"] == 3
    assert agy_row["sessions"] == 2
    assert agy_row["observations"] == 4
    assert agy_row["unavailable"] == 1
    assert capture["unavailable"][0]["reason"] == "duplicate transcript copy"
    dashboard = payload(out / "review.html")
    assert len(dashboard["record"]["sources"]) == 2

    # A symlinked product root pointing at the same brain directory must not inflate sources.
    linked_home = tmp_path / "linked-home"
    monkeypatch.setenv("HOME", str(linked_home))
    real_brain = linked_home / ".gemini/antigravity/brain"
    write_rows(
        real_brain / f"{app_id}/.system_generated/logs/transcript_full.jsonl",
        *shared_rows,
    )
    cli_parent = linked_home / ".gemini/antigravity-cli"
    cli_parent.mkdir(parents=True)
    (cli_parent / "brain").symlink_to(real_brain)
    sessions, coverage, _ = session_watch.refresh(session_watch.local_stores(), {})
    linked_row = next(item for item in coverage["stores"] if item["harness"] == "Antigravity")
    assert len(sessions) == 1
    assert linked_row["sources"] == 1
    assert linked_row["sessions"] == 1
    assert linked_row["observations"] == 3
    assert linked_row["unavailable"] == 0


def test_antigravity_duplicate_copy_prefers_bound_receipts_over_uuid_order(tmp_path):
    from kestrel.integrations.antigravity_session import Receipt, read_antigravity_session
    from kestrel.verification import Audit

    duplicate = "00000000-0000-4000-8000-000000000001"
    primary = "ffffffff-ffff-4fff-8fff-ffffffffffff"
    assert duplicate < primary

    rows = [
        {"step_index": 0, "type": "USER_INPUT", "content": PRIVATE_TEXT},
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "tool_calls": [{"name": "write_file", "args": {"Path": "confirmation.json"}}],
        },
        {"step_index": 2, "type": "GENERIC", "status": "DONE", "content": "Created file."},
    ]
    dup_logs = tmp_path / duplicate / ".system_generated/logs"
    primary_logs = tmp_path / primary / ".system_generated/logs"
    write_rows(dup_logs / "transcript_full.jsonl", *rows)
    write_rows(primary_logs / "transcript_full.jsonl", *rows)

    receipts = primary_logs / "transcript.kestrel"
    receipts.mkdir()
    receipt = Receipt(
        conversation=primary,
        step=2,
        tool="write_file",
        tool_call_id="call-primary",
        audit=Audit(
            objective="Prefer verified copy over UUID sort order",
            protocol_id="paired-window-endpoint",
            protocol_version=3,
            protocol_sha256="b" * 64,
            elapsed_seconds=0.01,
            changed_path="confirmation.json",
            findings=[],
        ),
    )
    (receipts / f"{primary}-000000000002.json").write_text(receipt.model_dump_json())

    store = session_watch.Store(
        "Antigravity", tmp_path, "*/.system_generated/logs/transcript*.jsonl",
        read_antigravity_session,
    )
    sessions, coverage, _ = session_watch.refresh([store], {})
    row = coverage["stores"][0]
    assert len(sessions) == 1
    assert sessions[0].session_id == primary
    assert any(
        obs.kind == "verification" and obs.tool_call_id == "call-primary"
        for obs in sessions[0].observations
    )
    assert row["sessions"] == 1
    assert row["observations"] == 4
    assert row["unavailable"] == 1
    assert coverage["unavailable"] == [
        {
            "harness": "Antigravity",
            "path": str((dup_logs / "transcript_full.jsonl").resolve()),
            "reason": "duplicate transcript copy",
        }
    ]
