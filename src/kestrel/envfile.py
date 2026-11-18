"""Load a local ``.env`` into ``os.environ`` without a dotenv dependency.

Existing process environment wins (not overridden). Empty values are skipped so a
blank ``.env.example`` copy does not look like a configured key. Values are never
logged. Pytest and ``KESTREL_SKIP_DOTENV=1`` skip automatic loading so tests cannot
pick up a developer's secrets.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SKIP_ENV = "KESTREL_SKIP_DOTENV"
_PATH_ENV = "KESTREL_DOTENV"


def parse_env_text(text: str) -> dict[str, str]:
    """Parse KEY=VALUE lines. Does not execute the file."""
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        if not _KEY.match(key):
            continue
        val = val.strip()
        quoted = len(val) >= 2 and val[0] == val[-1] and val[0] in "'\""
        if val and not quoted and " #" in val:
            val = val[: val.index(" #")].rstrip()
        if quoted:
            val = val[1:-1]
        out[key] = val
    return out


def find_env_file(start: Path | None = None) -> Path | None:
    """Nearest ``.env`` walking up from ``start`` (cwd by default), including ``$HOME``."""
    cur = (start or Path.cwd()).resolve()
    home = Path.home().resolve()
    for folder in [cur, *cur.parents]:
        candidate = folder / ".env"
        if candidate.is_file():
            return candidate
        if folder == home:
            break
    return None


def apply_env_file(path: Path, *, override: bool = False) -> list[str]:
    """Set keys from ``path``. Returns names applied, never values."""
    names: list[str] = []
    parsed = parse_env_text(path.read_text(encoding="utf-8"))
    for key, value in parsed.items():
        if not value:
            continue
        if not override and key in os.environ:
            continue
        os.environ[key] = value
        names.append(key)
    return names


def _skip_automatic() -> bool:
    if os.environ.get(_SKIP_ENV) in {"1", "true", "yes"}:
        return True
    return bool(os.environ.get("PYTEST_CURRENT_TEST"))


def load_kestrel_env(
    *,
    start: Path | None = None,
    override: bool = False,
    force: bool = False,
) -> Path | None:
    """Load ``.env`` into the process. ``force`` is for tests; CLI leaves it false."""
    if not force and _skip_automatic():
        return None
    explicit = os.environ.get(_PATH_ENV)
    path = Path(explicit).expanduser() if explicit else find_env_file(start)
    if path is None or not path.is_file():
        return None
    apply_env_file(path, override=override)
    return path
