"""Creates chat sessions for the HTTP routes and enforces who may start what."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from kestrel.api.chat.comparison_review import ComparisonReviewUnavailable
from kestrel.api.chat.engine import ChatEngine, ChatSession, SessionLimits
from kestrel.api.chat.export import persist_chat_session
from kestrel.api.chat.replay import DEFAULT_SCENARIO, ReplayEngine, list_scenarios
from kestrel.api.protocol import ChatMode

if TYPE_CHECKING:
    from kestrel.api.app import Settings

MODE_LABELS: dict[str, str] = {
    "workspace": (
        "Can read recorded runs, traces, grades, and resource use; draft notes under proposals/."
    ),
    "design": (
        "Design mode: can read suites (dev variants only), AgentSpec, requests, "
        "profiles; cannot read recorded results or held-out variants; can write proposals only."
    ),
    "analysis": (
        "Analysis mode (explicit): can read runs and reports, read-only; writes nothing."
    ),
    "comparison-review": "Read-only review of one operator-selected comparison proposal.",
}

LIVE_ENGINES = frozenset({"ldp", "pi"})
BUDGET_NOTICES: dict[str, str] = {
    "ldp": (
        "Live chat sends your messages and workspace file contents to the LDP/LMI model "
        "configured on this machine and is billed by that provider. Kestrel cannot see the "
        "price in advance. Per-session caps apply (turns, minutes, and a USD cost cap). "
        "Nothing is spent until you confirm."
    ),
    "pi": (
        "Live chat sends your messages and workspace file contents to the model configured in "
        "your own Pi setup and is billed by that provider. Kestrel cannot see the price in "
        "advance. Per-session caps apply (turns, minutes, and a USD cost cap). Nothing is spent "
        "until you confirm."
    ),
}


class ChatRefused(PermissionError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


class ChatManager:
    def __init__(self, settings: Settings, workspace: Path) -> None:
        self.settings = settings
        self.workspace = workspace
        self.limits = SessionLimits()
        self.sessions: dict[str, ChatSession] = {}

    # ------------------------------------------------------------------ capabilities
    def capabilities(self) -> dict[str, Any]:
        engine = self.settings.chat
        return {
            "engine": engine,
            "live_allowed": self.settings.allow_chat,
            "scenarios": list_scenarios(self.settings.chat_replay_dir or _default_dir())
            if engine == "replay"
            else [],
            "limits": self.limits.to_json(),
            "budget_notice": BUDGET_NOTICES.get(engine) if engine else None,
        }

    def _make_engine(self) -> ChatEngine:
        kind = self.settings.chat
        if kind == "replay":
            return ReplayEngine(self.settings.chat_replay_dir, self.settings.chat_replay_delay_ms)
        if kind == "ldp":
            if not self.settings.allow_chat:
                raise ChatRefused("live_chat_disabled", "start the server with --allow-chat")
            try:
                from kestrel.api.chat.ldp import LdpChatEngine
            except ImportError as exc:
                raise ChatRefused(
                    "ldp_unavailable",
                    "the LDP chat engine needs the 'ldp' extra: pip install 'fhkestrel[ldp]'",
                ) from exc
            return LdpChatEngine()
        if kind == "pi":
            if not self.settings.allow_chat:
                raise ChatRefused("live_chat_disabled", "start the server with --allow-chat")
            from kestrel.api.chat.pi_rpc import PiRpcEngine  # lazy: needs the user's `pi`

            return PiRpcEngine()
        raise ChatRefused("chat_disabled", "start the server with --chat replay (offline)")

    # ------------------------------------------------------------------ sessions
    async def create(
        self, mode: ChatMode, scenario: str | None, budget_confirmed: bool
    ) -> ChatSession:
        if self.settings.chat is None:
            raise ChatRefused("chat_disabled", "start the server with --chat replay (offline)")
        if self.settings.chat in LIVE_ENGINES and not budget_confirmed:
            raise ChatRefused(
                "budget_not_confirmed",
                "live chat needs an explicit budget confirmation for this session",
            )
        if mode == "comparison-review" and self.settings.chat not in LIVE_ENGINES:
            raise ChatRefused("review_unavailable", "comparison-review requires LDP or Pi chat")
        engine = self._make_engine()
        # one conversation at a time: starting a new one ends the old (and any live process)
        for old in list(self.sessions.values()):
            await old.close()
        self.sessions.clear()
        session = ChatSession(
            engine,
            mode,
            self.workspace,
            scenario=scenario or (DEFAULT_SCENARIO if self.settings.chat == "replay" else None),
            limits=self.limits,
        )
        session.archive = self._archive
        try:
            await session.start()
        except ComparisonReviewUnavailable as exc:
            raise ChatRefused("review_unavailable", str(exc)) from None
        self.sessions[session.id] = session
        return session

    def _archive(self, session: ChatSession) -> None:
        persist_chat_session(
            self.workspace,
            session_id=session.id,
            engine=session.engine.name,
            mode=session.mode,
            events=session.history,
        )

    def get(self, session_id: str) -> ChatSession | None:
        return self.sessions.get(session_id)

    async def close_all(self) -> None:
        for s in list(self.sessions.values()):
            await s.close()
        self.sessions.clear()

    def info(self, s: ChatSession) -> dict[str, Any]:
        return {
            "session_id": s.id,
            "engine": s.engine.name,
            "mode": s.mode,
            "live": s.engine.live,
            "mode_label": MODE_LABELS[s.mode],
            "scenarios": self.capabilities()["scenarios"],
            "limits": s.limits.to_json(),
        }


def _default_dir() -> Path:
    from kestrel.api.chat.replay import FIXTURES_DIR

    return FIXTURES_DIR
