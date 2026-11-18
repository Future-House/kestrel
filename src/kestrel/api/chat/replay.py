"""Replay engine: a fake chat engine that emits ``kestrel.chat/v1`` from recorded JSONL fixtures.

No model, no network, no subprocess: it exists so the UI (and the session/route plumbing) can be
built and tested offline, and so recorded Pi runs can be replayed through the same interface.

Fixture format (one JSON object per line; blank lines and ``#`` comment lines are ignored):

- an event: the ``kestrel.chat/v1`` fields minus ``protocol``/``session_id``/``seq``/``ts``.
  ``turn_id`` is filled in by the engine (write ``"$turn"``); ``id`` and ``message_id`` values are
  prefixed with the turn id so multi-turn sessions never collide. The echo of the user's own
  ``user_message`` is emitted automatically at the start of each turn.
- ``{"_control": "wait_permission", "id": "p1"}``: pause until the UI answers that
  ``permission_request``; the answer selects the branch (``allow`` | ``deny``).
- ``{"_control": "wait_cancel"}``: pause until the UI sends ``cancel`` (branch ``cancelled``).
- ``"_when": "allow" | "deny" | "cancelled"`` on any line: emit only on that branch. Once a turn
  is cancelled, lines without ``_when: cancelled`` are skipped.
- ``"_delay_ms": n``: pause before the line (default: the engine's ``delay_ms``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from typing import Any

from kestrel.api.chat.engine import ChatEngine, EngineContext
from kestrel.api.protocol import Cancel, PermissionResponse, UserMessage

FIXTURES_DIR = Path(__file__).parent / "fixtures"
DEFAULT_SCENARIO = "normal_turn"
WAIT_TIMEOUT_S = 300.0
_PREFIXED = ("id", "message_id")


class UnknownScenario(ValueError):
    pass


class UnknownPermission(ValueError):
    pass


def list_scenarios(fixtures_dir: Path = FIXTURES_DIR) -> list[str]:
    return sorted(p.stem for p in fixtures_dir.glob("*.jsonl"))


def load_script(scenario: str, fixtures_dir: Path = FIXTURES_DIR) -> list[dict[str, Any]]:
    if scenario not in list_scenarios(fixtures_dir):  # also blocks path traversal
        raise UnknownScenario(f"unknown replay scenario {scenario!r}")
    out: list[dict[str, Any]] = []
    path = fixtures_dir / f"{scenario}.jsonl"
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path.name}:{n}: not JSON: {exc}") from None
        if not isinstance(obj, dict):
            raise ValueError(f"{path.name}:{n}: expected an object")
        out.append(obj)
    return out


class ReplayEngine(ChatEngine):
    name = "replay"
    live = False

    def __init__(self, fixtures_dir: Path | None = None, delay_ms: int = 0) -> None:
        self.fixtures_dir = fixtures_dir or FIXTURES_DIR
        self.delay_ms = delay_ms
        self._ctx: EngineContext | None = None
        self._script: list[dict[str, Any]] = []
        self._turn = 0
        self._task: asyncio.Task[None] | None = None
        self._waiters: dict[str, asyncio.Future[str]] = {}
        self._cancel = asyncio.Event()

    def scenarios(self) -> list[str]:
        return list_scenarios(self.fixtures_dir)

    async def start(self, ctx: EngineContext) -> None:
        self._ctx = ctx
        self._script = load_script(ctx.scenario or DEFAULT_SCENARIO, self.fixtures_dir)

    async def handle(self, msg: UserMessage | PermissionResponse | Cancel) -> None:
        if isinstance(msg, UserMessage):
            self._turn += 1
            self._cancel = asyncio.Event()
            self._task = asyncio.create_task(self._run_turn(f"t{self._turn}", msg.text))
        elif isinstance(msg, PermissionResponse):
            fut = self._waiters.get(msg.id)
            if fut is None or fut.done():
                raise UnknownPermission(f"no pending permission request {msg.id!r}")
            fut.set_result(msg.decision)
        else:
            self._cancel.set()
            for fut in self._waiters.values():
                if not fut.done():
                    fut.set_result("cancelled")

    async def close(self) -> None:
        self._cancel.set()
        for fut in self._waiters.values():
            if not fut.done():
                fut.cancel()
        if self._task is not None and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task

    # ------------------------------------------------------------------ playback
    def _remap_paths(self, ev: dict[str, Any]) -> dict[str, Any]:
        """Fixtures say ``suites/bench/...``; point them at a suite that exists in the workspace
        so 'files touched' links open a real file (no-op when ``bench`` exists)."""
        ws = self._ctx.workspace if self._ctx else None
        if ws is None or (ws / "suites" / "bench").exists():
            return ev
        suites = sorted(p.name for p in (ws / "suites").glob("*") if (p / "suite.yaml").is_file())
        if not suites:
            return ev
        new = f"suites/{suites[0]}/"
        return json.loads(json.dumps(ev).replace("suites/bench/", new))

    def _fill(self, line: dict[str, Any], turn: str) -> dict[str, Any]:
        ev = self._remap_paths({k: v for k, v in line.items() if not k.startswith("_")})
        if ev.get("turn_id") == "$turn":
            ev["turn_id"] = turn
        for key in _PREFIXED:
            if isinstance(ev.get(key), str):
                ev[key] = f"{turn}-{ev[key]}"
        return ev

    async def _run_turn(self, turn: str, text: str) -> None:
        ctx = self._ctx
        assert ctx is not None
        await ctx.emit({"type": "user_message", "turn_id": turn, "text": text})
        branch: str | None = None
        ended = False
        try:
            for line in self._script:
                when = line.get("_when")
                if when is not None and when != branch:
                    continue
                if self._cancel.is_set() and branch is None:
                    branch = "cancelled"
                if branch == "cancelled" and when != "cancelled":
                    continue
                ctl = line.get("_control")
                if ctl == "wait_permission":
                    branch = await self._wait(f"{turn}-{line['id']}")
                    continue
                if ctl == "wait_cancel":
                    branch = await self._wait("__cancel__")
                    continue
                delay = line.get("_delay_ms", self.delay_ms)
                if delay:
                    await asyncio.sleep(delay / 1000)
                ev = self._fill(line, turn)
                await ctx.emit(ev)
                ended = ev["type"] == "turn_end"
                if ended:
                    break
        except TimeoutError:
            await ctx.emit(
                {
                    "type": "error",
                    "turn_id": turn,
                    "code": "replay_timeout",
                    "message": "replay waited too long for a UI response",
                    "recoverable": False,
                }
            )
        except asyncio.CancelledError:
            raise
        finally:
            self._waiters.clear()
        if not ended:
            await ctx.emit({"type": "turn_end", "turn_id": turn, "reason": "error"})

    async def _wait(self, key: str) -> str:
        fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        if self._cancel.is_set():
            return "cancelled"
        self._waiters[key] = fut  # resolved by a PermissionResponse or by Cancel
        try:
            return await asyncio.wait_for(fut, WAIT_TIMEOUT_S)
        finally:
            self._waiters.pop(key, None)
