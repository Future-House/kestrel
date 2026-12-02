"""Agent-session refusal for scientific approvals.

The chat engine launches the agent with ``KESTREL_AGENT_SESSION=1``. Every function that records a
*scientific* human judgment (variant approve/reject/review/edit, review-gate decisions,
pre-registration lock, comparison design approvals and evidence confirmations) calls
:func:`refuse_in_agent_session` first, so an agent cannot record these decisions even by shelling
out to the CLI or importing the Python functions. The guard lives
in the backend functions, not in the UI or in a prompt.

This is a seatbelt against an agent acting in good faith inside a session Kestrel started, not a
sandbox against a hostile process (which could unset the variable); containment of the agent
process is the chat engine's job (see ``kestrel.api.chat``).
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
            "(status: proposed) and ask the scientist to review it in the panel or CLI."
        )
