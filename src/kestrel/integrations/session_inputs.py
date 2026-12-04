"""Select and normalize CLI session inputs before accounting or publication."""

from pathlib import Path
from typing import Annotated

import typer

from kestrel.installation import pi_session_paths
from kestrel.integrations.claude_session import read_claude_sessions
from kestrel.integrations.codex_session import read_codex_sessions
from kestrel.integrations.gemini_session import read_gemini_sessions
from kestrel.integrations.opencode_session import read_opencode_session
from kestrel.integrations.pi_session import read_pi_session
from kestrel.models.observation import ObservedSession

ClaudeInput = Annotated[bool, typer.Option(help="Read local Claude Code transcripts.")]
CodexInput = Annotated[
    bool, typer.Option(help="Read explicitly selected Codex paginated rollouts.")
]
GeminiInput = Annotated[bool, typer.Option(help="Read local Gemini CLI main-session JSONL.")]
OpenCodeInput = Annotated[bool, typer.Option(help="Read one compact OpenCode 1.19.6 export.")]


def read_saved_sessions(
    paths: list[Path] | None,
    *,
    claude: bool,
    codex: bool,
    opencode: bool = False,
    gemini: bool = False,
    separate: bool = False,
) -> list[ObservedSession]:
    if sum((claude, codex, gemini, opencode)) > 1:
        raise ValueError(
            "Choose only one session format: --claude, --codex, --gemini, or --opencode."
        )
    if claude:
        return read_claude_sessions(paths, separate=separate)
    if codex:
        return read_codex_sessions(paths)
    if gemini:
        return read_gemini_sessions(paths, separate=separate)
    if opencode:
        if not paths or len(paths) != 1:
            raise ValueError("Supply exactly one compact OpenCode session export.")
        return [read_opencode_session(paths[0])]
    return [read_pi_session(path) for path in pi_session_paths(paths)]
