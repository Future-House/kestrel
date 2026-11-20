"""Chat routes (registered with ``--chat``). Chat sessions can modify the workspace through the
agent, so they need ``--allow-writes`` like every other non-GET request."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from kestrel.api.chat.engine import SessionClosed, TurnInProgress
from kestrel.api.chat.export import CHAT_ARCHIVE_DIR, list_chat_archives, read_chat_archive
from kestrel.api.chat.manager import ChatManager, ChatRefused
from kestrel.api.chat.replay import UnknownPermission, UnknownScenario
from kestrel.api.events import next_event
from kestrel.api.files import sha256_bytes
from kestrel.api.paths import UnsafePath
from kestrel.api.protocol import ChatClientMessage, ChatMode
from kestrel.api.service import Forbidden, Invalid, NotFoundError, ServiceError
from kestrel.api.workspace import (
    MAX_CHAT_UPLOAD_BYTES,
    UPLOADS_DIR,
    WorkspaceError,
    save_chat_upload,
)


class NewSession(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: ChatMode = "workspace"
    scenario: str | None = None
    budget_confirmed: bool = False


class ChatUpload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    content_b64: str = Field(default="", max_length=6_000_000)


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

    @app.post("/api/chat/uploads")
    def chat_upload(body: ChatUpload) -> dict[str, Any]:
        try:
            data = base64.b64decode(body.content_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise Invalid(["content_b64 is not valid base64"]) from exc
        if len(data) > MAX_CHAT_UPLOAD_BYTES:
            raise Invalid([f"upload exceeds {MAX_CHAT_UPLOAD_BYTES} bytes"])
        try:
            dest = save_chat_upload(mgr.workspace, body.name, data)
        except WorkspaceError as exc:
            raise Invalid([str(exc)]) from None
        rel = dest.resolve().relative_to(mgr.workspace.resolve()).as_posix()
        if not rel.startswith(UPLOADS_DIR + "/"):
            raise Invalid(["upload did not land under uploads/"])
        return {"path": rel, "bytes": len(data), "sha256": sha256_bytes(data)}

    @app.get("/api/chat/archives")
    def chat_archives() -> dict[str, Any]:
        return {"archives": list_chat_archives(mgr.workspace)}

    @app.get("/api/chat/archives/{session_id}")
    def chat_archive(session_id: str) -> dict[str, Any]:
        try:
            body = read_chat_archive(mgr.workspace, session_id)
        except (FileNotFoundError, UnsafePath):
            raise NotFoundError("no such chat archive") from None
        return {
            "session_id": session_id,
            "path": f"{CHAT_ARCHIVE_DIR}/{session_id}.txt",
            "body": body,
        }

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

    @app.get("/api/chat/sessions/{session_id}/trace")
    def chat_trace(session_id: str) -> dict[str, Any]:
        s = _session(session_id)
        return {
            "session_id": s.id,
            "engine": s.engine.name,
            "mode": s.mode,
            "events": s.history,
        }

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
                        ev = await next_event(q, app.state.shutdown_event, wait)
                        if ev is None:
                            return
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
