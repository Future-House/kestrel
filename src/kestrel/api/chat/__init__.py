"""Chat for the local UI: engine interface, sessions, replay, LDP, and optional Pi.

Protocol: ``kestrel.chat/v1`` (``kestrel.api.protocol``). Base-install except ``routes``
(``api`` extra). The LDP engine needs the ``ldp`` extra and ``--chat ldp --allow-chat``. The Pi
adapter (empty ``chat`` extra; npm, not pip) is imported lazily, never started without
``--allow-chat``, and is not used against a real Pi in this project.
"""

from kestrel.api.chat.engine import (
    ChatEngine,
    ChatSession,
    EngineContext,
    SessionLimits,
)

__all__ = ["ChatEngine", "ChatSession", "EngineContext", "SessionLimits"]
