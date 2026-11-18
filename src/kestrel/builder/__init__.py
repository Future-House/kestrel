"""Builder agent (M3): an LLM in an Aviary environment writes recipes; code verifies them.

``core`` (session, tools, budget) has no Aviary dependency. ``env`` (``BuilderEnv``),
``agents`` (``ScriptedBuilderAgent``, live ``SimpleAgent``), and running ``designer``
(``KestrelBuilderDesigner``) need the ``ldp``/``builder`` extra and are imported lazily.
"""

from __future__ import annotations

from kestrel.builder.core import (
    BUILDER_VERSION,
    PROMPT_ID,
    BuilderBudget,
    BuilderSession,
    NullMeter,
    aut_models,
)
from kestrel.builder.designer import KestrelBuilderDesigner

__all__ = [
    "BUILDER_VERSION",
    "PROMPT_ID",
    "BuilderBudget",
    "BuilderSession",
    "KestrelBuilderDesigner",
    "NullMeter",
    "aut_models",
]
