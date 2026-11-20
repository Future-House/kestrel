"""Replay engine, session plumbing, and chat routes. Offline: recorded fixtures only."""

from __future__ import annotations

import asyncio
import base64
import json
import threading
import time
from pathlib import Path

import pytest

from kestrel.api.chat import ChatSession, SessionLimits
from kestrel.api.chat.engine import SessionClosed, TurnInProgress
from kestrel.api.chat.replay import (
    ReplayEngine,
    UnknownPermission,
    UnknownScenario,
    list_scenarios,
    load_script,
)
from kestrel.api.protocol import Cancel, PermissionResponse, UserMessage, chat_event_adapter

SCENARIOS = {"normal_turn", "permission_request", "denied_permission", "error", "cancel"}


def make(scenario: str, ws: Path, **kw) -> ChatSession:
    return ChatSession(ReplayEngine(), "design", ws, scenario=scenario, **kw)


async def types(s: ChatSession, until_end: bool = True, timeout: float = 3.0) -> list[str]:
    q = s.subscribe()
    out: list[str] = []
    async with asyncio.timeout(timeout):
        while True:
            e = await q.get()
            out.append(e["type"])
            if until_end and e["type"] == "turn_end":
                return out


async def test_all_required_fixtures_exist_and_parse() -> None:
    assert set(list_scenarios()) >= SCENARIOS
    for name in list_scenarios():
        script = load_script(name)
        assert script, name
        assert any(line.get("type") == "turn_end" for line in script), name


async def test_normal_turn(tmp_path: Path) -> None:
    s = make("normal_turn", tmp_path)
    await s.start()
    await s.handle(UserMessage(text="what is in the AgentSpec?"))
    got = await types(s)
    assert got[0] == "user_message" and got[-1] == "turn_end"
    assert "assistant_delta" in got and "assistant_message" in got and "tool_call" in got
    events = s.history
    assert [e["seq"] for e in events] == list(range(len(events)))
    assert events[0]["text"] == "what is in the AgentSpec?"
    assert events[-1]["reason"] == "complete"
    for e in events:
        chat_event_adapter.validate_python(e)  # every emitted event is on-protocol


async def test_permission_allow_then_files_touched(tmp_path: Path) -> None:
    s = make("permission_request", tmp_path)
    await s.start()
    await s.handle(UserMessage(text="propose variants"))
    q = s.subscribe()
    req = None
    while req is None:
        e = await asyncio.wait_for(q.get(), 3)
        if e["type"] == "permission_request":
            req = e
    assert req["kind"] == "write" and req["turn_id"] == "t1" and req["id"] == "t1-p1"
    await s.handle(PermissionResponse(id=req["id"], decision="allow"))
    rest = []
    while True:
        e = await asyncio.wait_for(q.get(), 3)
        rest.append(e["type"])
        if e["type"] == "turn_end":
            break
    assert "files_touched" in rest and rest[-1] == "turn_end"


async def test_permission_denied_path_writes_nothing(tmp_path: Path) -> None:
    s = make("permission_request", tmp_path)
    await s.start()
    await s.handle(UserMessage(text="propose"))
    q = s.subscribe()
    while (await asyncio.wait_for(q.get(), 3))["type"] != "permission_request":
        pass
    await s.handle(PermissionResponse(id="t1-p1", decision="deny"))
    seen = []
    while True:
        e = await asyncio.wait_for(q.get(), 3)
        seen.append(e["type"])
        if e["type"] == "turn_end":
            break
    assert "files_touched" not in seen


async def test_denied_permission_fixture_has_policy_denial_and_user_denial(tmp_path: Path) -> None:
    s = make("denied_permission", tmp_path)
    await s.start()
    await s.handle(UserMessage(text="fetch the dataset card"))
    q = s.subscribe()
    first_tool = None
    while True:
        e = await asyncio.wait_for(q.get(), 3)
        if e["type"] == "tool_call" and first_tool is None:
            first_tool = e
        if e["type"] == "permission_request":
            break
    assert first_tool and first_tool["state"] == "denied"  # denied by policy, no card needed
    await s.handle(PermissionResponse(id="t1-p1", decision="deny"))
    tools = []
    while True:
        e = await asyncio.wait_for(q.get(), 3)
        if e["type"] == "tool_call":
            tools.append(e)
        if e["type"] == "turn_end":
            break
    assert tools[-1]["state"] == "denied"


async def test_unknown_permission_is_rejected(tmp_path: Path) -> None:
    s = make("permission_request", tmp_path)
    await s.start()
    with pytest.raises(UnknownPermission):
        await s.handle(PermissionResponse(id="nope", decision="allow"))


async def test_error_fixture(tmp_path: Path) -> None:
    s = make("error", tmp_path)
    await s.start()
    await s.handle(UserMessage(text="x"))
    await types(s)
    err = next(e for e in s.history if e["type"] == "error")
    assert err["code"] == "engine_error" and err["recoverable"] is True
    assert s.history[-1]["reason"] == "error"


async def test_cancel_fixture(tmp_path: Path) -> None:
    s = make("cancel", tmp_path)
    await s.start()
    await s.handle(UserMessage(text="scan everything"))
    q = s.subscribe()
    while (await asyncio.wait_for(q.get(), 3))["type"] != "tool_call":
        pass
    await s.handle(Cancel())
    while True:
        e = await asyncio.wait_for(q.get(), 3)
        if e["type"] == "turn_end":
            break
    assert e["reason"] == "cancelled"
    # the session is reusable after a cancel
    await s.handle(UserMessage(text="again"))
    await asyncio.sleep(0.05)
    assert any(e["type"] == "user_message" and e["turn_id"] == "t2" for e in s.history)
    await s.handle(Cancel())
    await asyncio.wait_for(_until_end(s), 3)
    assert s.history[-1]["turn_id"] == "t2" and s.history[-1]["reason"] == "cancelled"


async def test_cancel_before_script_reaches_wait(tmp_path: Path) -> None:
    eng = ReplayEngine(delay_ms=30)
    s = ChatSession(eng, "design", tmp_path, scenario="cancel")
    await s.start()
    await s.handle(UserMessage(text="go"))
    await s.handle(Cancel())  # arrives while the script is still streaming
    await asyncio.wait_for(_until_end(s), 3)
    assert s.history[-1]["reason"] == "cancelled"


async def _until_end(s: ChatSession) -> None:
    while not s.history or s.history[-1]["type"] != "turn_end":
        await asyncio.sleep(0.01)


async def test_one_turn_at_a_time_and_resume(tmp_path: Path) -> None:
    s = make("cancel", tmp_path)
    await s.start()
    await s.handle(UserMessage(text="a"))
    with pytest.raises(TurnInProgress):
        await s.handle(UserMessage(text="b"))
    await s.handle(Cancel())
    await asyncio.wait_for(_until_end(s), 3)
    # a reconnecting client resumes after the last seq it saw
    q = s.subscribe(since_seq=1)
    first = await q.get()
    assert first["seq"] == 2


async def test_turn_cap_ends_session(tmp_path: Path) -> None:
    s = make("normal_turn", tmp_path, limits=SessionLimits(max_turns=1))
    await s.start()
    await s.handle(UserMessage(text="1"))
    await asyncio.wait_for(_until_end(s), 3)
    await s.handle(UserMessage(text="2"))
    assert s.history[-2]["code"] == "session_cap" and s.history[-1]["reason"] == "session_cap"
    assert s.closed
    with pytest.raises(SessionClosed):
        await s.handle(UserMessage(text="3"))


async def test_time_cap(tmp_path: Path) -> None:
    s = make("normal_turn", tmp_path, limits=SessionLimits(max_session_minutes=0.0))
    await s.start()
    await asyncio.sleep(0.01)
    await s.handle(UserMessage(text="late"))
    assert s.history[-1]["reason"] == "session_cap" and "time cap" in s.history[-2]["message"]


async def test_unknown_scenario_and_traversal(tmp_path: Path) -> None:
    for bad in ("nope", "../replay", "../../etc/passwd"):
        with pytest.raises(UnknownScenario):
            await make(bad, tmp_path).start()


async def test_files_touched_remapped_to_existing_suite(workspace_dir: Path) -> None:
    s = make("permission_request", workspace_dir)  # workspace has suites/bench
    await s.start()
    await s.handle(UserMessage(text="x"))
    await asyncio.sleep(0.05)
    await s.handle(PermissionResponse(id="t1-p1", decision="allow"))
    await asyncio.wait_for(_until_end(s), 3)
    ft = next(e for e in s.history if e["type"] == "files_touched")
    assert (workspace_dir / ft["paths"][0]).is_file()


# ------------------------------------------------------------------ HTTP routes
pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from kestrel.api.app import Settings, create_app  # noqa: E402

TOKEN = "c" * 40


def client(ws: Path, **kw) -> TestClient:
    app = create_app(
        Settings(
            workspace=ws, allow_writes=True, actor="expert:t", csrf_token=TOKEN, chat="replay", **kw
        )
    )
    return TestClient(app, base_url="http://127.0.0.1", headers={"X-Kestrel-Token": TOKEN})


def sse(text: str) -> list[dict]:
    return [json.loads(x[6:]) for x in text.splitlines() if x.startswith("data: ")]


def test_routes_default_session_is_workspace(workspace_dir: Path) -> None:
    with client(workspace_dir) as c:
        r = c.post("/api/chat/sessions", json={"scenario": "normal_turn"})
        assert r.status_code == 200, r.text
        info = r.json()
        assert info["mode"] == "workspace"
        assert "Design mode" not in info["mode_label"]


def test_routes_full_turn(workspace_dir: Path) -> None:
    with client(workspace_dir) as c:
        caps = c.get("/api/chat").json()
        assert caps["engine"] == "replay" and set(caps["scenarios"]) >= SCENARIOS
        assert caps["limits"]["max_cost_usd"] == 2.0
        r = c.post("/api/chat/sessions", json={"mode": "design", "scenario": "normal_turn"})
        assert r.status_code == 200, r.text
        info = r.json()
        assert info["engine"] == "replay" and info["live"] is False
        assert info["limits"]["max_cost_usd"] == 2.0
        assert "Design mode" in info["mode_label"] and "held-out" in info["mode_label"]
        sid = info["session_id"]
        assert (
            c.post(
                f"/api/chat/sessions/{sid}/messages", json={"type": "user_message", "text": "hi"}
            ).status_code
            == 202
        )
        r = c.get(f"/api/chat/sessions/{sid}/events", params={"limit": 20, "max_seconds": 2})
        evs = sse(r.text)
        assert evs[0]["type"] == "user_message" and evs[-1]["type"] == "turn_end"
        assert "id: 0" in r.text
        # resume after the last seq
        r2 = c.get(
            f"/api/chat/sessions/{sid}/events",
            params={"max_seconds": 0.3},
            headers={"Last-Event-ID": "2"},
        )
        assert next(e["seq"] for e in sse(r2.text)) == 3


def test_routes_guards(workspace_dir: Path) -> None:
    with client(workspace_dir) as c:
        assert (
            c.post("/api/chat/sessions", json={"mode": "design", "scenario": "../x"}).status_code
            == 422
        )
        assert c.post("/api/chat/sessions", json={"mode": "wild"}).status_code == 422
        assert (
            c.post("/api/chat/sessions/nope/messages", json={"type": "cancel"}).status_code == 404
        )
        sid = c.post("/api/chat/sessions", json={"mode": "analysis", "scenario": "cancel"}).json()[
            "session_id"
        ]
        assert (
            "Analysis mode"
            in c.post("/api/chat/sessions", json={"mode": "analysis"}).json()["mode_label"]
        )
        # the previous session was ended (and forgotten) by starting a new one
        r = c.post(f"/api/chat/sessions/{sid}/messages", json={"type": "user_message", "text": "x"})
        assert r.status_code == 404
        # no scientific-approval message type exists
        sid2 = c.post("/api/chat/sessions", json={"mode": "design"}).json()["session_id"]
        for bad in (
            {"type": "approve_variant", "id": "x"},
            {"type": "permission_response", "id": "p", "decision": "maybe"},
        ):
            assert c.post(f"/api/chat/sessions/{sid2}/messages", json=bad).status_code == 422
        # token still required
        bare = TestClient(c.app, base_url="http://127.0.0.1")
        assert bare.post("/api/chat/sessions", json={"mode": "design"}).status_code == 403


def test_chat_disabled_by_default(workspace_dir: Path) -> None:
    app = create_app(Settings(workspace=workspace_dir, allow_writes=True, csrf_token=TOKEN))
    c = TestClient(app, base_url="http://127.0.0.1", headers={"X-Kestrel-Token": TOKEN})
    assert c.get("/api/session").json()["chat"]["engine"] is None
    assert c.post("/api/chat/sessions", json={"mode": "design"}).status_code in (404, 405)


def test_live_chat_needs_flag_and_budget(workspace_dir: Path) -> None:
    from kestrel.api.__main__ import parse_args

    with pytest.raises(SystemExit):
        parse_args(["--workspace", str(workspace_dir), "--chat", "pi"])  # no --allow-chat
    with pytest.raises(SystemExit):
        parse_args(["--workspace", str(workspace_dir), "--allow-chat"])  # not with replay/none
    app = create_app(
        Settings(
            workspace=workspace_dir, allow_writes=True, csrf_token=TOKEN, chat="pi", allow_chat=True
        )
    )
    with TestClient(app, base_url="http://127.0.0.1", headers={"X-Kestrel-Token": TOKEN}) as c:
        assert c.get("/api/chat").json()["budget_notice"]
        r = c.post("/api/chat/sessions", json={"mode": "design"})  # budget not confirmed
        assert r.status_code == 403 and r.json()["error"] == "budget_not_confirmed"


def test_upload_and_trace(workspace_dir: Path) -> None:
    with client(workspace_dir) as c:
        r = c.post(
            "/api/chat/uploads",
            json={"name": "hello world.txt", "content_b64": base64.b64encode(b"hi").decode()},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["path"] == "uploads/hello-world.txt"
        assert (workspace_dir / "uploads" / "hello-world.txt").read_bytes() == b"hi"
        created = c.post(
            "/api/chat/sessions", json={"mode": "design", "scenario": "normal_turn"}
        )
        sid = created.json()["session_id"]
        c.post(f"/api/chat/sessions/{sid}/messages", json={"type": "user_message", "text": "hi"})
        tr = c.get(f"/api/chat/sessions/{sid}/trace")
        assert tr.status_code == 200
        events = tr.json()["events"]
        assert any(e["type"] == "user_message" for e in events)


def test_session_is_archived_in_export_format(workspace_dir: Path) -> None:
    with client(workspace_dir) as c:
        sid = c.post(
            "/api/chat/sessions", json={"mode": "design", "scenario": "normal_turn"}
        ).json()["session_id"]
        c.post(f"/api/chat/sessions/{sid}/messages", json={"type": "user_message", "text": "hi"})
        c.get(f"/api/chat/sessions/{sid}/events", params={"limit": 20, "max_seconds": 2})
        listed = c.get("/api/chat/archives").json()["archives"]
        assert listed and listed[0]["session_id"] == sid
        got = c.get(f"/api/chat/archives/{sid}").json()
        text = got["body"]
        assert got["path"] == f".kestrel/chat/{sid}.txt"
        assert f"session_id: {sid}" in text
        assert "You: hi" in text
        assert "--- kestrel.chat/v1 ---" in text
        assert (workspace_dir / ".kestrel" / "chat" / f"{sid}.txt").read_text(
            encoding="utf-8"
        ) == text


def test_thread_safety_of_watcher_with_chat(workspace_dir: Path) -> None:
    # sanity: both background machineries start/stop cleanly together
    with client(workspace_dir, watch_poll_s=0.05):
        time.sleep(0.15)
    assert threading.active_count() >= 1
