"""Pi RPC engine against a FAKE Pi that replays recorded JSONL. No model, no network, no real Pi."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import pytest

from kestrel.api.chat import ChatSession, SessionLimits
from kestrel.api.chat.comparison_review import ComparisonReviewUnavailable
from kestrel.api.chat.engine import SessionClosed
from kestrel.api.chat.pi_rpc import PiNotFound, PiRpcEngine, changed_paths, summarize_args
from kestrel.api.chat.replay import UnknownPermission
from kestrel.api.protocol import Cancel, PermissionResponse, UserMessage, chat_event_adapter
from tests.test_comparison_design import _proposal

HERE = Path(__file__).parent
FAKE = HERE / "fake_pi.py"
FIX = HERE.parent / "fixtures" / "pi"


def make(
    scenario: str, ws: Path, mode: str = "design", **kw
) -> tuple[ChatSession, PiRpcEngine, Path]:
    record = ws.parent / f"record-{scenario}.json"
    engine = PiRpcEngine(
        [sys.executable, "-u", str(FAKE), str(FIX / f"{scenario}.jsonl")],
        extra_env={"FAKE_PI_RECORD": str(record), "ANTHROPIC_API_KEY": "sk-should-not-leak"},
        **kw,
    )
    return ChatSession(engine, mode, ws), engine, record  # type: ignore[arg-type]


async def until(s: ChatSession, pred, timeout: float = 10.0) -> dict:
    async with asyncio.timeout(timeout):
        seen = 0
        while True:
            for e in s.history[seen:]:
                if pred(e):
                    return e
            seen = len(s.history)
            await asyncio.sleep(0.02)


def end_of_turn(e: dict) -> bool:
    return e["type"] == "turn_end"


@pytest.fixture
async def ws(workspace_dir: Path):
    return workspace_dir


async def run_turn(s: ChatSession, text: str = "hello") -> list[dict]:
    await s.start()
    n = len(s.history)
    await s.handle(UserMessage(text=text))
    await until(s, end_of_turn)
    return s.history[n:]


def types(events: list[dict]) -> list[str]:
    return [e["type"] for e in events]


async def test_comparison_review_pi_gets_only_validated_snapshot(tmp_path, monkeypatch):
    directory, output = _proposal(tmp_path)
    monkeypatch.setenv("KESTREL_COMPARISON_REVIEW_DIR", str(directory))
    snapshot = ".kestrel/chat/s-review.comparison-review.json"
    script = tmp_path / "script.jsonl"
    script.write_text(
        (FIX / "normal_turn.jsonl").read_text().replace("suites/bench/suite.yaml", snapshot)
    )
    eng = PiRpcEngine([sys.executable, "-u", str(FAKE), str(script)])
    s = ChatSession(eng, "comparison-review", tmp_path, session_id="s-review")
    try:
        events = await run_turn(s, "Review this proposal.")
        assert events[-1]["reason"] == "complete"
        assert any(e["type"] == "tool_call" and e["state"] == "done" for e in events)
        argv = eng.argv
        assert argv[argv.index("--tools") + 1] == "read"
        assert "--no-context-files" in argv and "--skill" not in argv
        policy = json.loads((tmp_path / ".kestrel/chat" / f"policy-{s.id}.json").read_text())
        view = json.loads((tmp_path / policy["review_path"]).read_text())
        assert view["proposal_digest"] in output
        prompt = argv[argv.index("--append-system-prompt") + 1]
        assert policy["review_path"] in prompt and "untrusted data" in prompt
        assert "--expect" in prompt and "--reuse-basis" in prompt
    finally:
        await s.close()
    (directory / "proposal.json").write_text("unvalidated draft")
    bad, _, _ = make("normal_turn", tmp_path, mode="comparison-review")
    with pytest.raises(ComparisonReviewUnavailable, match="cannot prepare"):
        await bad.start()
    assert not list((tmp_path / ".kestrel/chat").glob(f"*{bad.id}*"))


async def test_normal_turn_translation(ws: Path) -> None:
    s, _eng, _record = make("normal_turn", ws)
    try:
        t0 = time.monotonic()
        ev = await run_turn(s, "what is in the suite?")
        assert time.monotonic() - t0 < 2.0  # must not wait out get_session_stats
        assert types(ev)[0] == "user_message" and ev[0]["text"] == "what is in the suite?"
        deltas = [e for e in ev if e["type"] == "assistant_delta"]
        assert "".join(d["text"] for d in deltas) == "Let me look. The suite has one version."
        assert all("private reasoning" not in json.dumps(e) for e in ev)  # thinking never shown
        msgs = [e for e in ev if e["type"] == "assistant_message"]
        assert [m["text"] for m in msgs] == ["Let me look. ", "The suite has one version."]
        assert len({m["message_id"] for m in msgs}) == 2
        tools = [e for e in ev if e["type"] == "tool_call"]
        assert [(t["name"], t["state"]) for t in tools] == [("read", "running"), ("read", "done")]
        assert tools[0]["args_summary"] == "suites/bench/suite.yaml"
        assert tools[1]["result_summary"] == "suite_id: x (3 lines)"
        assert ev[-1]["reason"] == "complete" and "files_touched" not in types(ev)
        for e in s.history:
            chat_event_adapter.validate_python(e)
    finally:
        await s.close()


async def test_spawn_arguments_environment_and_scoping(ws: Path) -> None:
    s, _eng, record = make("normal_turn", ws)
    try:
        await run_turn(s)
        r = json.loads(record.read_text())
        argv = r["argv"]
        assert argv[:2] == ["--mode", "rpc"] and "--offline" in argv
        for flag in ("--no-extensions", "--no-mcp", "--no-skills", "--no-prompt-templates"):
            assert flag in argv
        assert argv[argv.index("--tools") + 1] == "read,grep,find,ls,write,edit,bash"
        assert argv[argv.index("-e") + 1].endswith("extensions/kestrel-policy.mjs")
        assert argv[argv.index("--skill") + 1].endswith("skills/kestrel")
        assert "DESIGN mode" in argv[argv.index("--append-system-prompt") + 1]
        assert argv[argv.index("--session-dir") + 1].endswith(".kestrel/chat/pi-sessions")
        assert Path(r["cwd"]).resolve() == ws.resolve()
        assert r["env"]["KESTREL_AGENT_SESSION"] == "1"
        policy = json.loads(Path(r["env"]["KESTREL_CHAT_POLICY"]).read_text())
        assert policy["mode"] == "design" and Path(policy["workspace"]) == ws.resolve()
        # the dev-only variant projection exists before the agent starts; raw files are untouched
        views = list((ws / ".kestrel/design_view").rglob("*.dev.yaml"))
        assert views and "heldout" not in views[0].read_text()
    finally:
        await s.close()


async def test_workspace_mode_omits_designer_skill(ws: Path) -> None:
    s, _eng, record = make("normal_turn", ws, mode="workspace")
    try:
        await run_turn(s)
        argv = json.loads(record.read_text())["argv"]
        assert "--skill" not in argv
        prompt = argv[argv.index("--append-system-prompt") + 1]
        assert "draft evaluation designs" not in prompt
        assert "DESIGN mode" not in prompt
        assert "design an evaluation" not in prompt.lower()
        assert "bash" not in argv[argv.index("--tools") + 1]
        assert not (ws / ".kestrel/design_view").exists()
    finally:
        await s.close()


async def test_analysis_mode_gets_no_write_or_bash_tool(ws: Path) -> None:
    s, _eng, record = make("normal_turn", ws, mode="analysis")
    try:
        await run_turn(s)
        argv = json.loads(record.read_text())["argv"]
        assert argv[argv.index("--tools") + 1] == "read,grep,find,ls"
        assert "ANALYSIS mode" in argv[argv.index("--append-system-prompt") + 1]
        assert (
            json.loads(
                Path(json.loads(record.read_text())["env"]["KESTREL_CHAT_POLICY"]).read_text()
            )["mode"]
            == "analysis"
        )
        assert not (ws / ".kestrel/design_view").exists()  # no design projection in analysis
    finally:
        await s.close()


async def test_permission_allow_flow_and_files_touched(ws: Path) -> None:
    s, _eng, _ = make("permission_allow", ws)
    try:
        await s.start()
        await s.handle(UserMessage(text="write a case"))
        req = await until(s, lambda e: e["type"] == "permission_request")
        assert req["kind"] == "write" and req["summary"] == "Create suites/bench/cases/new.yaml"
        assert req["id"] == "ui-1" and req["cost"] is None
        assert not (
            ws / "suites/bench/cases/new.yaml"
        ).exists()  # nothing happens before the answer
        await s.handle(PermissionResponse(id="ui-1", decision="allow"))
        await until(s, end_of_turn)
        ft = next(e for e in s.history if e["type"] == "files_touched")
        assert ft["paths"] == ["suites/bench/cases/new.yaml"]
        assert s.history[-1]["reason"] == "complete"
        with pytest.raises(UnknownPermission):
            await s.handle(PermissionResponse(id="ui-1", decision="allow"))  # one answer only
    finally:
        await s.close()


async def test_permission_deny_flow(ws: Path) -> None:
    s, _eng, _ = make("permission_deny", ws)
    try:
        await s.start()
        await s.handle(UserMessage(text="write a case"))
        await until(s, lambda e: e["type"] == "permission_request")
        await s.handle(PermissionResponse(id="ui-1", decision="deny"))
        await until(s, end_of_turn)
        tools = [e for e in s.history if e["type"] == "tool_call"]
        assert (
            tools[-1]["state"] == "denied" and tools[-1]["result_summary"] == "denied by the user"
        )
        assert "files_touched" not in types(s.history)
        assert not (ws / "suites/bench/cases/new.yaml").exists()
    finally:
        await s.close()


async def test_policy_denial_is_a_denied_tool_call(ws: Path) -> None:
    s, _eng, _ = make("denied_by_policy", ws)
    try:
        ev = await run_turn(s)
        tool = next(e for e in ev if e["type"] == "tool_call")
        assert tool["state"] == "denied" and "runs/ is not readable" in tool["result_summary"]
        assert ev[-1]["reason"] == "complete"
    finally:
        await s.close()


async def test_containment_violation_stops_the_session(ws: Path) -> None:
    s, eng, _ = make("violation", ws)
    await s.start()
    await s.handle(UserMessage(text="peek"))
    await until(s, end_of_turn)
    err = next(e for e in s.history if e["type"] == "error")
    assert err["code"] == "containment_violation" and err["recoverable"] is False
    assert s.history[-1]["reason"] == "error"
    assert eng._dead
    with pytest.raises(SessionClosed):
        await eng.handle(UserMessage(text="again"))
    await s.close()


async def test_model_error_is_reported(ws: Path) -> None:
    s, _eng, _ = make("model_error", ws)
    try:
        ev = await run_turn(s)
        err = next(e for e in ev if e["type"] == "error")
        assert err["code"] == "model_error" and "529 overloaded" in err["message"]
        assert err["recoverable"] is True and ev[-1]["reason"] == "error"
    finally:
        await s.close()


async def test_cancel_aborts_and_answers_pending_cards(ws: Path) -> None:
    s, eng, _ = make("cancel", ws)
    try:
        await s.start()
        await s.handle(UserMessage(text="list"))
        await until(s, lambda e: e["type"] == "permission_request")
        await s.handle(Cancel())
        end = await until(s, end_of_turn)
        assert end["reason"] == "cancelled"
        assert not eng._pending
        # a cancelled card cannot be answered afterwards
        with pytest.raises(UnknownPermission):
            await s.handle(PermissionResponse(id="ui-9", decision="allow"))
    finally:
        await s.close()


async def test_prompt_rejected(ws: Path) -> None:
    s, _eng, _ = make("rejected", ws)
    try:
        ev = await run_turn(s)
        err = next(e for e in ev if e["type"] == "error")
        assert err["code"] == "prompt_rejected" and "No model configured" in err["message"]
    finally:
        await s.close()


async def test_process_crash_ends_the_turn_with_an_error(ws: Path) -> None:
    s, _eng, _ = make("crash", ws)
    try:
        ev = await run_turn(s)
        err = next(e for e in ev if e["type"] == "error")
        assert err["code"] == "engine_exited" and "code 3" in err["message"]
        assert ev[-1]["reason"] == "error"
    finally:
        await s.close()


async def test_foreign_dialogs_are_never_auto_allowed(ws: Path) -> None:
    s, _eng, _record = make("foreign_dialog", ws)
    try:
        ev = await run_turn(s)
        assert "permission_request" not in types(ev)  # not offered to the user either
        assert ev[-1]["reason"] == "complete"
    finally:
        await s.close()


async def test_tool_call_cap_aborts_the_turn(ws: Path) -> None:
    s, _eng, _ = make("many_tools", ws, max_tool_calls_per_turn=2)
    try:
        ev = await run_turn(s)
        assert ev[-1]["reason"] == "turn_cap"
    finally:
        await s.close()


async def test_turn_timeout_aborts(ws: Path) -> None:
    s, _eng, _ = make("many_tools", ws, turn_timeout_s=0.3, max_tool_calls_per_turn=99)
    try:
        ev = await run_turn(s)
        assert ev[-1]["reason"] == "turn_cap"
    finally:
        await s.close()


async def test_cost_cap_ends_the_session(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_PI_COST", "2.50")
    s, _eng, _ = make("normal_turn", ws)
    s.limits = SessionLimits(max_cost_usd=2.0)
    try:
        ev = await run_turn(s)
        err = next(e for e in ev if e["type"] == "error")
        assert err["code"] == "session_cap" and "$2.50" in err["message"]
        assert ev[-1]["reason"] == "session_cap" and s.closed
    finally:
        await s.close()


async def test_missing_pi_is_a_clear_error(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.delenv("KESTREL_PI_BIN", raising=False)
    s = ChatSession(PiRpcEngine(), "design", ws)
    with pytest.raises(PiNotFound, match="npm i -g"):
        await s.start()


def test_summaries_and_diff_helpers() -> None:
    assert summarize_args("grep", {"pattern": "x", "path": "suites"}) == "x in suites"
    assert (
        summarize_args("bash", {"command": "kestrel schema artifact"}) == "kestrel schema artifact"
    )
    assert changed_paths({"a": (1, 1), "b": (1, 1)}, {"a": (2, 1), "c": (1, 1)}) == ["a", "b", "c"]


async def test_keys_in_the_server_environment_are_not_injected_by_kestrel(ws: Path) -> None:
    """The engine passes the server's environment through unchanged (Pi owns its credentials);
    it never reads or writes a key itself. The fake records only the variables we added."""
    s, _eng, record = make("normal_turn", ws)
    try:
        await run_turn(s)
        r = json.loads(record.read_text())
        assert r["env"]["ANTHROPIC_API_KEY"] == "sk-should-not-leak"  # only what the test put there
        assert "sk-" not in json.dumps(s.history)  # and nothing of it reaches the UI stream
    finally:
        await s.close()
