"""Agent-session refusal for scientific approvals.

Harness operators can set ``KESTREL_AGENT_SESSION=1`` so guarded approval functions refuse
calls from that session. A process can unset the marker; it is not an authorization boundary.
"""

from __future__ import annotations

import os

AGENT_SESSION_ENV = "KESTREL_AGENT_SESSION"


class AgentSessionRefused(PermissionError):
    """A scientific-approval action was attempted from an agent session."""


def in_agent_session() -> bool:
    return os.environ.get(AGENT_SESSION_ENV, "").strip().lower() in {"1", "true", "yes"}


def refuse_in_agent_session(action: str) -> None:
    if in_agent_session():
        raise AgentSessionRefused(
            f"refused: '{action}' is a scientific decision and may only be done by a person "
            f"({AGENT_SESSION_ENV}=1 is set, so this is an agent session). Propose the change "
            "and ask the scientist to review it separately."
        )
