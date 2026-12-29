"""Run campaign tasks through an agent adapter and record what is known about each outcome."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any, Protocol

from kestrel.campaign.plan import AgentSpec
from kestrel.campaign.proposal import models_note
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
    store: Store, task: str, adapter: Adapter, **options: Any
) -> tuple[str, State, str | None]:
    """Run one attempt and return its ID, final state and reason. ``options`` go to the store."""
    with store.lock(task) as lock:
        attempt = store.start(task, **options)
        journal = Journal(store, attempt)
        sent = False
        reply = None
        try:
            store.place_inputs(attempt)
            spec = store.agents(attempt["campaign_id"])[attempt["agent"]]
            async with adapter(spec, attempt, lock, journal) as session:
                store.session(attempt, session.id, **session.details)
                if attempt["planning"]:
                    attempt["prompt"] += models_note(session.details.get("models") or [])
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
            state = await _in_thread(
                store.finish, attempt["id"], state, reason=reason, reply=reply
            )
        return attempt["id"], state, store.explanation(attempt["id"])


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


async def _in_thread(function: Callable[..., Any], /, *args: Any, **options: Any) -> Any:
    """Archive and check outputs without delaying the limits of attempts still in progress.

    A cancelled caller waits, because it holds the lock that covers this work.
    """
    work = asyncio.ensure_future(asyncio.to_thread(function, *args, **options))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        await asyncio.wait({work})
        raise


async def run_campaign(
    store: Store, campaign: str, adapter: Adapter,
    report: Callable[[str, str, str | None], None] = lambda *_: None,
) -> bool:
    """Run ready tasks, each at most once and up to ``limits.max_parallel`` at a time.

    Return whether every task outside an abandoned investigation succeeded.
    """
    with store.running(campaign):
        store.recover()
        await _dispatch(store, campaign, adapter, report)
        view = store.snapshot(campaign)
    open_ = {item["id"] for item in view["investigations"] if not item["abandoned"]}
    return all(
        task["status"] == State.SUCCEEDED
        for task in view["tasks"] if task["investigation"] in open_
    )


async def _dispatch(
    store: Store, campaign: str, adapter: Adapter, report: Callable[[str, str, str | None], None]
) -> None:
    limit = store.snapshot(campaign)["limits"]["max_parallel"]
    tried: set[str] = set()
    # Refused while others ran. A workspace or a reservation may be free once one of them ends.
    waiting: set[str] = set()
    active: dict[asyncio.Task, tuple[str, int]] = {}
    ends = 0
    failure: Exception | None = None
    try:
        while True:
            for task in store.ready(campaign) if failure is None else ():
                if len(active) == limit:
                    break
                if task not in tried | waiting:
                    tried.add(task)
                    active[asyncio.create_task(run_task(store, task, adapter))] = (task, ends)
            if not active:
                break
            done, _ = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
            before = ends
            for turn, (task, started) in [(turn, active.pop(turn)) for turn in done]:
                try:
                    report(*turn.result())
                    ends += 1
                except Refused as error:
                    if active or ends > started:
                        waiting.add(task)
                        tried.discard(task)
                    else:
                        report(task, "refused", str(error))
                except Exception as error:  # Let the other attempts end before raising it.
                    failure = failure or error
            if ends > before or not active:
                waiting.clear()
    finally:
        for turn in active:
            turn.cancel()
        await asyncio.gather(*active, return_exceptions=True)
    if failure is not None:
        raise failure
