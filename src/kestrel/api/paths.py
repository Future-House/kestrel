"""Strict path handling for the local API: identifiers in, files strictly inside the runs dir out.

Every user-supplied path segment (run id, case id, designer name) must match ``SAFE_ID``
before it touches the filesystem, and every resolved path (after following symlinks) must
stay inside the runs directory. Anything else is reported as "not found" so the API never
reveals whether a path outside the runs directory exists.
"""

from __future__ import annotations

import re
from pathlib import Path

# Letters, digits, '.', '_', '-'; must start with a letter or digit (so never '.' or '..').
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")


class UnsafePath(ValueError):
    """A path segment or resolved path failed validation (reported to clients as 404)."""


def check_id(value: str, what: str) -> str:
    if not SAFE_ID.fullmatch(value) or ".." in value:
        raise UnsafePath(f"invalid {what}")
    return value


def resolve_inside(root: Path, *segments: str) -> Path:
    """``root / segments`` resolved; raises ``UnsafePath`` if it escapes ``root``."""
    base = root.resolve()
    target = base.joinpath(*segments).resolve()
    if target != base and not target.is_relative_to(base):
        raise UnsafePath("path escapes runs directory")
    return target
