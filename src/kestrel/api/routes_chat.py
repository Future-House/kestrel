"""Chat routes (registered with ``--chat``). Chat sessions can modify the workspace through the
agent, so they need ``--allow-writes`` like every other non-GET request."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict

from kestrel.api.chat.engine import SessionClosed, TurnInProgress
from kestrel.api.chat.manager import ChatManager, ChatRefused
from kestrel.api.chat.replay import UnknownPermission, UnknownScenario
from kestrel.api.protocol import ChatClientMessage, ChatMode
from kestrel.api.service import Forbidden, Invalid, NotFoundError, ServiceError


class NewSession(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: ChatMode
    scenario: str | None = None
    budget_confirmed: bool = False


class ChatForbidden(Forbidden):
    pass


class SessionConflict(ServiceError):
    status, code = 409, "chat_conflict"


def register_chat_routes(app: FastAPI, mgr: ChatManager) -> None:
    @app.get("/api/chat")
    def chat_capabilities() -> dict[str, Any]:
        return mgr.capabilities()

    @app.post("/api/chat/sessions")
    async def chat_create(body: NewSession) -> dict[str, Any]:
        try:
            session = await mgr.create(body.mode, body.scenario, body.budget_confirmed)
        except ChatRefused as exc:
            err = ChatForbidden(exc.detail)
            err.code = exc.code
            raise err from None
        except UnknownScenario as exc:
            raise Invalid([str(exc)]) from None
        return mgr.info(session)

    def _session(session_id: str):
        s = mgr.get(session_id)
        if s is None:
            raise NotFoundError("no such chat session")
        return s

    @app.post("/api/chat/sessions/{session_id}/messages", status_code=202)
    async def chat_message(session_id: str, body: ChatClientMessage) -> dict[str, Any]:
        s = _session(session_id)
        try:
            await s.handle(body)
        except SessionClosed:
            raise SessionConflict("this chat session has ended; start a new one") from None
        except TurnInProgress:
            raise SessionConflict("a turn is already in progress; cancel it or wait") from None
        except UnknownPermission as exc:
            raise Invalid([str(exc)]) from None
        return {"ok": True}

    @app.get("/api/chat/sessions/{session_id}/events")
    async def chat_events(
        session_id: str,
        request: Request,
        limit: int | None = None,
        max_seconds: float | None = None,
    ) -> StreamingResponse:
        """SSE of ``kestrel.chat/v1`` events with ``id: <seq>``. Resumes from ``Last-Event-ID``.
        ``limit``/``max_seconds`` end the stream early (curl, tests)."""
        s = _session(session_id)
        try:
            since = int(request.headers.get("last-event-id", "-1"))
        except ValueError:
            since = -1
        q = s.subscribe(since)

        async def gen():
            loop = asyncio.get_running_loop()
            deadline = loop.time() + max_seconds if max_seconds else None
            sent = 0
            try:
                while True:
                    wait = 15.0
                    if deadline is not None:
                        wait = max(0.01, min(wait, deadline - loop.time()))
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=wait)
                    except TimeoutError:
                        if deadline is not None and loop.time() >= deadline:
                            return
                        yield b": keepalive\n\n"
                        if await request.is_disconnected():
                            return
                        continue
                    data = json.dumps(ev, separators=(",", ":"))
                    yield f"id: {ev['seq']}\ndata: {data}\n\n".encode()
                    sent += 1
                    if limit is not None and sent >= limit:
                        return
            finally:
                s.unsubscribe(q)

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
