"""LDP chat engine: ScriptedChatAgent only. No model, no network, no live LMI calls."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

pytest.importorskip("ldp")
pytest.importorskip("aviary.core")
pytest.importorskip("fastapi")

from aviary.core import Message
from fastapi.testclient import TestClient
from ldp.agent import Agent

from kestrel.agent_session import AGENT_SESSION_ENV
from kestrel.api.__main__ import parse_args
from kestrel.api.app import Settings, create_app
from kestrel.api.chat import ChatSession, SessionLimits
from kestrel.api.chat.ldp import LdpChatEngine, NullMeter, ScriptedChatAgent
from kestrel.api.chat.policy import DENY_PREFIX, DESIGN_VIEW_DIR
from kestrel.api.protocol import Cancel, PermissionResponse, UserMessage, chat_event_adapter

TOKEN = "l" * 40


class FakeMeter:
    def __init__(self, usd: float) -> None:
        self._usd = usd

    def usd(self) -> float:
        return self._usd

    def tokens(self) -> int:
        return 0


class HangAgent(Agent):
    async def init_state(self, tools):
        return None

    async def get_asv(self, agent_state, obs):
        await asyncio.sleep(30)
        return await Agent.wrap_action(Message(content="late")), agent_state, 0.0


def engine(calls: list[tuple[str, dict]], **kw) -> LdpChatEngine:
    return LdpChatEngine(ScriptedChatAgent(calls), live=False, **kw)


def session(ws: Path, calls: list[tuple[str, dict]], mode: str = "design", **kw) -> ChatSession:
    return ChatSession(engine(calls, **kw), mode, ws)  # type: ignore[arg-type]


async def until(s: ChatSession, pred, timeout: float = 8.0) -> dict:
    async with asyncio.timeout(timeout):
        seen = 0
        while True:
            for e in s.history[seen:]:
                if pred(e):
                    return e
            seen = len(s.history)
            await asyncio.sleep(0.02)


async def wait_end(s: ChatSession) -> dict:
    return await until(s, lambda e: e["type"] == "turn_end")


def types_of(s: ChatSession) -> list[str]:
    return [e["type"] for e in s.history]


async def test_read_then_message_no_delta(workspace_dir: Path) -> None:
    s = session(
        workspace_dir,
        [
            ("read", {"path": "suites/bench/suite.yaml"}),
            ("__message__", {"text": "the suite is a synthetic fixture"}),
        ],
    )
    await s.start()
    await s.handle(UserMessage(text="what is the suite?"))
    end = await wait_end(s)
    assert end["reason"] == "complete"
    assert "assistant_delta" not in types_of(s)
    assert "assistant_message" in types_of(s)
    tools = [e for e in s.history if e["type"] == "tool_call"]
    assert tools[0]["name"] == "read" and tools[0]["state"] == "running"
    assert tools[-1]["state"] == "done"
    msg = next(e for e in s.history if e["type"] == "assistant_message")
    assert "synthetic" in msg["text"]
    for e in s.history:
        chat_event_adapter.validate_python(e)
    assert s.engine.live is False
    assert isinstance(s.engine._meter, NullMeter)  # type: ignore[attr-defined]
    assert s.engine._meter.usd() == 0  # type: ignore[attr-defined]


async def test_design_view_materialized_and_raw_variants_denied(workspace_dir: Path) -> None:
    s = session(
        workspace_dir,
        [
            ("read", {"path": "suites/bench/variants/toy-science-agent.variants.yaml"}),
            ("__message__", {"text": "denied, as expected"}),
        ],
    )
    await s.start()
    view = workspace_dir / DESIGN_VIEW_DIR
    assert any(view.rglob("*.dev.yaml"))
    await s.handle(UserMessage(text="show variants"))
    await wait_end(s)
    denied = [e for e in s.history if e["type"] == "tool_call" and e["state"] == "denied"]
    assert denied and "held-out" in (denied[0]["result_summary"] or "").lower()


async def test_write_asks_then_allow_touches_files(workspace_dir: Path) -> None:
    dest = "suites/bench/cases/from-chat.yaml"
    s = session(
        workspace_dir,
        [
            ("write", {"path": dest, "content": "schema_version: kestrel.design_request/v2\n"}),
            ("__message__", {"text": "proposed a case"}),
        ],
    )
    await s.start()
    await s.handle(UserMessage(text="add a case"))
    req = await until(s, lambda e: e["type"] == "permission_request")
    assert req["kind"] == "write" and dest in req["summary"]
    await s.handle(PermissionResponse(id=req["id"], decision="allow"))
    await wait_end(s)
    assert (workspace_dir / dest).is_file()
    ft = next(e for e in s.history if e["type"] == "files_touched")
    assert dest in ft["paths"]


async def test_write_denied_by_user_writes_nothing(workspace_dir: Path) -> None:
    dest = "suites/bench/cases/nope.yaml"
    s = session(
        workspace_dir,
        [("write", {"path": dest, "content": "x"}), ("__message__", {"text": "ok"})],
    )
    await s.start()
    await s.handle(UserMessage(text="write"))
    req = await until(s, lambda e: e["type"] == "permission_request")
    await s.handle(PermissionResponse(id=req["id"], decision="deny"))
    await wait_end(s)
    assert not (workspace_dir / dest).exists()
    denied = [e for e in s.history if e["type"] == "tool_call" and e["state"] == "denied"]
    assert denied


async def test_scientific_kestrel_approve_never_subprocesses(
    workspace_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a, **_k):
        raise AssertionError("denied scientific commands must not spawn kestrel")

    monkeypatch.setattr("subprocess.run", boom)
    s = session(
        workspace_dir,
        [
            (
                "kestrel",
                {
                    "command": "variants approve suites/bench/variants/"
                    "toy-science-agent.variants.yaml --by expert:x"
                },
            ),
            ("__message__", {"text": "refused"}),
        ],
    )
    await s.start()
    await s.handle(UserMessage(text="approve it"))
    await wait_end(s)
    denied = next(e for e in s.history if e["type"] == "tool_call" and e["state"] == "denied")
    assert "scientific" in (denied["result_summary"] or "").lower()
    assert DENY_PREFIX not in (denied["result_summary"] or "")


async def test_kestrel_version_sets_agent_session_env(
    workspace_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, str] = {}

    class R:
        returncode = 0
        stdout = "0.1.0.dev0"
        stderr = ""

    def fake_run(*_a, **kw):
        seen.update(kw.get("env") or {})
        return R()

    monkeypatch.setattr("subprocess.run", fake_run)
    s = session(
        workspace_dir,
        [("kestrel", {"command": "version"}), ("__message__", {"text": "0.1.0.dev0"})],
    )
    await s.start()
    await s.handle(UserMessage(text="version"))
    await wait_end(s)
    assert seen.get(AGENT_SESSION_ENV) == "1"
    assert os.environ.get(AGENT_SESSION_ENV) != "1"


async def test_kestrel_schema_offline_subprocess(workspace_dir: Path) -> None:
    s = session(
        workspace_dir,
        [("kestrel", {"command": "schema artifact"}), ("__message__", {"text": "schema shown"})],
    )
    await s.start()
    await s.handle(UserMessage(text="show schema"))
    await wait_end(s)
    done = [e for e in s.history if e["type"] == "tool_call" and e["state"] == "done"]
    assert done and done[0]["name"] == "kestrel"


async def test_analysis_mode_cannot_write(workspace_dir: Path) -> None:
    dest = "suites/bench/cases/analysis.yaml"
    s = session(
        workspace_dir,
        [("write", {"path": dest, "content": "x"}), ("__message__", {"text": "blocked"})],
        mode="analysis",
    )
    await s.start()
    await s.handle(UserMessage(text="write"))
    await wait_end(s)
    assert not (workspace_dir / dest).exists()
    denied = [e for e in s.history if e["type"] == "tool_call" and e["state"] == "denied"]
    assert denied


async def test_grep_does_not_surface_heldout_paths(workspace_dir: Path) -> None:
    s = session(
        workspace_dir,
        [("grep", {"pattern": ".", "path": "."}), ("__message__", {"text": "done"})],
    )
    await s.start()
    await s.handle(UserMessage(text="search"))
    await wait_end(s)
    done = next(e for e in s.history if e["type"] == "tool_call" and e["state"] == "done")
    summary = done["result_summary"] or ""
    assert "variants/" not in summary and "runs/" not in summary


async def test_cost_cap_after_completion(workspace_dir: Path) -> None:
    s = ChatSession(
        LdpChatEngine(
            ScriptedChatAgent([("__message__", {"text": "one completion"})]),
            meter=FakeMeter(3.0),
            live=False,
        ),
        "design",
        workspace_dir,
        limits=SessionLimits(max_cost_usd=2.0),
    )
    await s.start()
    await s.handle(UserMessage(text="hi"))
    end = await wait_end(s)
    assert end["reason"] == "session_cap"
    assert any(e.get("code") == "session_cap" for e in s.history if e["type"] == "error")
    assert s.closed


async def test_cancel_hanging_turn(workspace_dir: Path) -> None:
    s = ChatSession(LdpChatEngine(HangAgent(), live=False), "design", workspace_dir)
    await s.start()
    await s.handle(UserMessage(text="wait"))
    await until(s, lambda e: e["type"] == "user_message")
    await s.handle(Cancel())
    end = await wait_end(s)
    assert end["reason"] == "cancelled"


async def test_unknown_permission_is_invalid(workspace_dir: Path) -> None:
    s = session(workspace_dir, [("__message__", {"text": "x"})])
    await s.start()
    with pytest.raises(Exception, match="pending permission"):
        await s.handle(PermissionResponse(id="nope", decision="allow"))
    await s.close()


def test_live_ldp_needs_flag_and_budget(workspace_dir: Path) -> None:
    with pytest.raises(SystemExit):
        parse_args(["--workspace", str(workspace_dir), "--chat", "ldp"])
    with pytest.raises(SystemExit):
        parse_args(["--workspace", str(workspace_dir), "--allow-chat"])
    args = parse_args(["--workspace", str(workspace_dir), "--chat", "ldp", "--allow-chat"])
    assert args.chat == "ldp" and args.allow_chat is True
    app = create_app(
        Settings(
            workspace=workspace_dir,
            allow_writes=True,
            csrf_token=TOKEN,
            chat="ldp",
            allow_chat=True,
        )
    )
    with TestClient(app, base_url="http://127.0.0.1", headers={"X-Kestrel-Token": TOKEN}) as c:
        caps = c.get("/api/chat").json()
        assert caps["engine"] == "ldp" and caps["budget_notice"]
        r = c.post("/api/chat/sessions", json={"mode": "design"})
        assert r.status_code == 403 and r.json()["error"] == "budget_not_confirmed"


def test_parse_args_keeps_replay_and_pi(workspace_dir: Path) -> None:
    assert parse_args(["--workspace", str(workspace_dir), "--chat", "replay"]).chat == "replay"
    with pytest.raises(SystemExit):
        parse_args(["--workspace", str(workspace_dir), "--chat", "pi"])
    pi = parse_args(["--workspace", str(workspace_dir), "--chat", "pi", "--allow-chat"])
    assert pi.chat == "pi"
