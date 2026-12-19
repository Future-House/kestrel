"""Bounded action details for local reviews of native sessions."""

import os
import re
import shlex
from pathlib import Path

_PRIVATE_PATH = re.compile(r"/(?:Users|home|private|var/folders|tmp)/[^\s\"'<>;|&]+")
_CREDENTIAL = re.compile(
    r"(?i)(?:\b(?:[\w-]*(?:token|password|secret)|[\w-]*api[_-]?key)\s*[=:]"
    r"|--(?:api-key|token|password|secret)\b|\bauthorization\s*:|\bbearer\s+"
    r"|\b(?:sk-|gh[pousr]_|AIza)[\w-]{20,}|-----BEGIN [\w ]*PRIVATE KEY-----)"
)


def tool_command(value: object, workspace: object = None) -> str | None:
    if isinstance(value, list) and value and all(isinstance(arg, str) for arg in value):
        value = shlex.join(value)
    if not isinstance(value, str) or not value.strip():
        return None
    if _CREDENTIAL.search(value):
        return None
    if isinstance(workspace, str) and workspace.startswith("/") and workspace != "/":
        value = value.replace(workspace.rstrip("/") + "/", "./").replace(workspace, ".")
    value = _PRIVATE_PATH.sub(lambda match: "…/" + Path(match[0]).name, value)
    return value[:2400] + ("\n…" if len(value) > 2400 else "")


def tool_path(value: object, workspace: object = None) -> str | None:
    if not isinstance(value, str) or not value.strip() or _CREDENTIAL.search(value):
        return None
    path = Path(os.path.normpath(value))
    if isinstance(workspace, str) and workspace.startswith("/"):
        root = Path(os.path.normpath(workspace))
        if path.is_absolute() and path.is_relative_to(root):
            path = path.relative_to(root)
    if path.is_absolute() or ".." in path.parts:
        return "…/" + path.name[:300]
    return path.as_posix()[:400]


def exit_code(value: object) -> int | None:
    return value if type(value) is int else None
