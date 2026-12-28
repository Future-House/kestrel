"""Run campaign tasks through an agent adapter and record what is known about each outcome."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any, Protocol

from kestrel.campaign.plan import AgentSpec
from kestrel.campaign.store import Refused, State, Store

POLL_SECONDS = 0.25
CANCEL_GRACE_SECONDS = 15.0


@dataclass(frozen=True)
class Turn:
    """How the agent says the turn ended. ``stop_reason`` uses ACP's vocabulary."""

    stop_reason: str
    reply: str = ""


class TurnRejected(Exception):
    """The agent answered the prompt with an error, so the turn is over."""


class Session(Protocol):
    id: str
    details: dict[str, Any]

    async def prompt(self, text: str) -> Turn: ...

    async def cancel(self) -> None: ...


class Journal:
    """What an adapter reports while it works."""

    def __init__(self, store: Store, attempt: dict[str, Any]):
        self._store = store
        self._attempt = attempt
        self.cost_usd: float | None = None
        self.log_path = store.log_path(attempt["id"])

    def launched(self, process_group: int) -> None:
        self._store.launched(self._attempt["id"], process_group)

    def event(self, kind: str, /, **data: Any) -> None:
        self._store.observe(self._attempt, kind, **data)

    def usage(self, *, session_usd: float | None, session_tokens: int | None) -> None:
        """Report cumulative totals for the agent's session."""
        cost = self._store.usage(
            self._attempt, session_usd=session_usd, session_tokens=session_tokens
        )
        self.cost_usd = cost if cost is not None else self.cost_usd


# Opens a new session, or the one named by the attempt's ``resume_session``. The lock descriptor
# must reach every process the adapter starts, and closing the context must stop them all.
Adapter = Callable[
    [AgentSpec, dict[str, Any], int, Journal], AbstractAsyncContextManager[Session]
]


async def run_task(
    store: Store, task: str, adapter: Adapter, *,
    retry: bool = False, resume: bool = False, agent: str | None = None,
) -> tuple[str, State, str | None]:
    """Run one attempt and return its ID, final state and reason."""
    with store.lock(task) as lock:
        attempt = store.start(task, retry=retry, resume=resume, agent=agent)
        journal = Journal(store, attempt)
        sent = False
        reply = None
        try:
            store.place_inputs(attempt)
            spec = store.agents(attempt["campaign_id"])[attempt["agent"]]
            async with adapter(spec, attempt, lock, journal) as session:
                store.session(attempt, session.id, **session.details)
                store.sending(attempt)
                sent = True
                state, reason, reply = await _turn(store, attempt, session, journal)
        except BaseException as error:
            if sent:
                state, reason = State.UNKNOWN, f"The turn was interrupted: {_describe(error)}"
            else:
                cancelled = store.cancel_requested(attempt["id"])
                state = State.CANCELLED if cancelled else State.FAILED
                reason = _describe(error)
            state = store.finish(attempt["id"], state, reason=reason)
            if not isinstance(error, Exception):
                raise
        else:
            state, reason = _finish(store, attempt["id"], state, reason, reply)
        return attempt["id"], state, reason


def _finish(
    store: Store, attempt: str, state: State, reason: str | None, reply: str | None
) -> tuple[State, str | None]:
    final = store.finish(attempt, state, reason=reason, reply=reply)
    return final, reason if final == state else store.reason(attempt)


async def _turn(
    store: Store, attempt: dict[str, Any], session: Session, journal: Journal
) -> tuple[State, str | None, str]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + attempt["seconds"]
    turn = asyncio.ensure_future(session.prompt(attempt["prompt"]))
    stop: str | None = None
    try:
        while not (await asyncio.wait({turn}, timeout=POLL_SECONDS))[0]:
            if stop is not None:
                if loop.time() > deadline:
                    return State.UNKNOWN, f"{stop} The agent did not confirm that it stopped.", ""
                continue
            reserve = attempt["reserve_usd"]
            if store.cancel_requested(attempt["id"]):
                stop = "Cancelled on request."
            elif loop.time() > deadline:
                stop = f"The attempt passed its {attempt['seconds']:g} second limit."
            elif reserve is not None and (journal.cost_usd or 0) > reserve:
                stop = f"The reported cost passed the ${reserve:.2f} reservation."
            if stop is not None:
                deadline = loop.time() + CANCEL_GRACE_SECONDS
                await session.cancel()
        try:
            result = turn.result()
        except TurnRejected as error:
            return State.FAILED, _describe(error), ""
    finally:
        if not turn.done():
            turn.cancel()
            await asyncio.gather(turn, return_exceptions=True)
    if result.stop_reason == "end_turn":
        return State.SUCCEEDED, None, result.reply
    if result.stop_reason == "cancelled":
        requested = store.cancel_requested(attempt["id"])
        state = State.CANCELLED if requested else State.FAILED
        return state, stop or "The agent cancelled the turn.", result.reply
    return State.FAILED, f"The agent stopped with {result.stop_reason}.", result.reply


def _describe(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}" if str(error) else type(error).__name__


async def run_campaign(
    store: Store, campaign: str, adapter: Adapter,
    report: Callable[[str, str, str | None], None] = lambda *_: None,
) -> bool:
    """Run ready tasks one at a time, each at most once. Return whether every task succeeded."""
    store.recover()
    tried: set[str] = set()
    while ready := [task for task in store.ready(campaign) if task not in tried]:
        tried.add(ready[0])
        try:
            report(*await run_task(store, ready[0], adapter))
        except Refused as error:
            report(ready[0], "refused", str(error))
    return all(task["status"] == State.SUCCEEDED for task in store.snapshot(campaign)["tasks"])
