"""Engine interface and session bookkeeping shared by replay, LDP, and optional Pi engines.

An engine turns UI messages (``kestrel.chat/v1`` client messages) into ``kestrel.chat/v1`` events
via the ``emit`` callback of its ``EngineContext``. The session stamps ``session_id`` / ``seq`` /
``ts``, validates every event against the protocol models (an engine cannot emit off-protocol
events), keeps a bounded history so a reconnecting UI can resume, and enforces turn/time caps.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import secrets
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kestrel.api.protocol import (
    Cancel,
    ChatMode,
    PermissionResponse,
    UserMessage,
    chat_event_adapter,
)

MAX_HISTORY = 5000
Emit = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class SessionLimits:
    max_turns: int = 20
    max_session_minutes: float = 30.0
    max_cost_usd: float = 2.0  # live engines only: read from the engine's own session stats

    def to_json(self) -> dict[str, Any]:
        return {
            "max_turns": self.max_turns,
            "max_session_minutes": self.max_session_minutes,
            "max_cost_usd": self.max_cost_usd,
        }


@dataclass
class EngineContext:
    session_id: str
    mode: ChatMode
    workspace: Path
    emit: Emit
    scenario: str | None = None
    limits: SessionLimits = field(default_factory=SessionLimits)


class ChatEngine(ABC):
    """Contract for chat engines (LDP in-process; optional Pi RPC adapter; replay fixtures)."""

    name: str = "engine"
    live: bool = False  # True = spends model tokens

    @abstractmethod
    async def start(self, ctx: EngineContext) -> None: ...

    @abstractmethod
    async def handle(self, msg: UserMessage | PermissionResponse | Cancel) -> None:
        """Process a UI message. Must return promptly; long work runs in a background task."""

    @abstractmethod
    async def close(self) -> None: ...


class ChatSession:
    def __init__(
        self,
        engine: ChatEngine,
        mode: ChatMode,
        workspace: Path,
        *,
        scenario: str | None = None,
        limits: SessionLimits | None = None,
        session_id: str | None = None,
    ) -> None:
        self.id = session_id or "s-" + secrets.token_hex(6)
        self.engine = engine
        self.mode = mode
        self.limits = limits or SessionLimits()
        self.scenario = scenario
        self.workspace = workspace
        self._events: list[dict[str, Any]] = []
        self._seq = 0
        self._subs: list[asyncio.Queue[dict[str, Any]]] = []
        self._turns = 0
        self._started = time.monotonic()
        self._closed = False
        self._turn_open = False
        self._lock = asyncio.Lock()
        self.archive: Callable[[ChatSession], None] | None = None

    # ---------------------------------------------------------------- events
    async def emit(self, partial: dict[str, Any]) -> dict[str, Any]:
        async with self._lock:
            raw = {
                **partial,
                "protocol": "kestrel.chat/v1",
                "session_id": self.id,
                "seq": self._seq,
                "ts": dt.datetime.now(dt.UTC).isoformat(),
            }
            event = chat_event_adapter.validate_python(raw).model_dump(mode="json")
            if event["type"] == "turn_end":
                self._turn_open = False
            self._seq += 1
            self._events.append(event)
            if len(self._events) > MAX_HISTORY:
                del self._events[: len(self._events) - MAX_HISTORY]
            for q in list(self._subs):
                with contextlib.suppress(asyncio.QueueFull):
                    q.put_nowait(event)
        if event["type"] == "turn_end":
            self._write_archive()
        if event["type"] == "turn_end" and event["reason"] == "session_cap" and not self._closed:
            await self.close()
        return event

    def subscribe(self, since_seq: int = -1) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=MAX_HISTORY + 1000)
        for e in self._events:
            if e["seq"] > since_seq:
                q.put_nowait(e)
        self._subs.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        if q in self._subs:
            self._subs.remove(q)

    @property
    def history(self) -> list[dict[str, Any]]:
        return list(self._events)

    # ---------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        await self.engine.start(
            EngineContext(
                session_id=self.id,
                mode=self.mode,
                workspace=self.workspace,
                emit=self.emit,
                scenario=self.scenario,
                limits=self.limits,
            )
        )

    def _over_time(self) -> bool:
        return (time.monotonic() - self._started) / 60 > self.limits.max_session_minutes

    async def handle(self, msg: UserMessage | PermissionResponse | Cancel) -> None:
        if self._closed:
            raise SessionClosed(self.id)
        if isinstance(msg, UserMessage):
            if self._turn_open:
                raise TurnInProgress(self.id)
            cap = None
            if self._turns >= self.limits.max_turns:
                cap = f"turn cap reached ({self.limits.max_turns} turns per session)"
            elif self._over_time():
                cap = f"session time cap reached ({self.limits.max_session_minutes:g} minutes)"
            if cap:
                turn_id = f"cap-{self._turns}"
                await self.emit(
                    {"type": "error", "turn_id": turn_id, "code": "session_cap", "message": cap}
                )
                await self.emit({"type": "turn_end", "turn_id": turn_id, "reason": "session_cap"})
                await self.close()
                return
            self._turns += 1
            self._turn_open = True
        await self.engine.handle(msg)

    def _write_archive(self) -> None:
        if self.archive is None:
            return
        with contextlib.suppress(OSError, ValueError):
            self.archive(self)

    async def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._write_archive()
            await self.engine.close()

    @property
    def closed(self) -> bool:
        return self._closed


class SessionClosed(RuntimeError):
    pass


class TurnInProgress(RuntimeError):
    pass
