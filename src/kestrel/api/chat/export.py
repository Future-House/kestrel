"""Chat transcript export and workspace archives.

Archives are the same text as a UI export: a readable transcript, then a
``kestrel.chat/v1`` JSONL block. They live under ``.kestrel/chat/`` so the assistant
cannot read them (containment treats ``.kestrel/`` as internals). A stored file is a
record, not a live session: opening it does not resume a model.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from kestrel.api.files import atomic_write_text, path_lock
from kestrel.api.paths import UnsafePath, check_id

CHAT_ARCHIVE_DIR = ".kestrel/chat"
PROTOCOL_BANNER = "--- kestrel.chat/v1 ---"


def format_chat_export(
    *,
    session_id: str | None = None,
    engine: str | None = None,
    mode: str | None = None,
    events: list[dict[str, Any]] | None = None,
) -> str:
    events = list(events or [])
    lines: list[str] = []
    if session_id:
        lines.append(f"session_id: {session_id}")
    if engine:
        lines.append(f"engine: {engine}")
    if mode:
        lines.append(f"mode: {mode}")
    lines.extend(_transcript_lines(events))
    if events:
        if lines:
            lines.append("")
        lines.append(PROTOCOL_BANNER)
        for event in events:
            lines.append(json.dumps(event, separators=(",", ":"), ensure_ascii=False))
    return "\n".join(lines)


def _transcript_lines(events: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    open_asst: dict[str, str] = {}
    emitted: set[str] = set()

    def flush(message_id: str) -> None:
        if message_id in emitted:
            return
        lines.append(f"Assistant: {open_asst.get(message_id, '')}")
        emitted.add(message_id)

    for event in events:
        kind = event.get("type")
        if kind == "user_message":
            lines.append(f"You: {event.get('text', '')}")
        elif kind == "assistant_delta":
            mid = str(event.get("message_id", ""))
            open_asst[mid] = open_asst.get(mid, "") + str(event.get("text", ""))
        elif kind == "assistant_message":
            mid = str(event.get("message_id", ""))
            open_asst[mid] = str(event.get("text", ""))
            flush(mid)
        elif kind == "tool_call":
            summary = event.get("result_summary") or event.get("args_summary") or ""
            lines.append(f"Tool {event.get('name', '')} ({event.get('state', '')}): {summary}")
        elif kind == "permission_request":
            lines.append(f"Permission: {event.get('summary', '')}")
        elif kind == "files_touched":
            paths = event.get("paths") or []
            lines.append("Files: " + ", ".join(str(p) for p in paths))
        elif kind == "error":
            lines.append(f"Error {event.get('code', '')}: {event.get('message', '')}")
        elif kind == "turn_end":
            for mid in list(open_asst):
                flush(mid)
            lines.append(f"Turn end: {event.get('reason', '')}")
    for mid in list(open_asst):
        flush(mid)
    return lines


def archive_dir(workspace: Path) -> Path:
    return Path(workspace).resolve() / ".kestrel" / "chat"


def persist_chat_session(
    workspace: Path,
    *,
    session_id: str,
    engine: str,
    mode: str,
    events: list[dict[str, Any]],
) -> Path | None:
    """Write or replace ``.kestrel/chat/<session_id>.txt``. Skip empty sessions."""
    if not events:
        return None
    sid = check_id(session_id, "session id")
    dest_dir = archive_dir(workspace)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{sid}.txt"
    resolved = dest.resolve()
    if not resolved.is_relative_to(dest_dir.resolve()):
        raise UnsafePath("chat archive escaped workspace")
    body = format_chat_export(session_id=sid, engine=engine, mode=mode, events=events)
    with path_lock(resolved):
        atomic_write_text(resolved, body)
    return resolved


def list_chat_archives(workspace: Path) -> list[dict[str, Any]]:
    dest_dir = archive_dir(workspace)
    if not dest_dir.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for path in dest_dir.iterdir():
        if not path.is_file() or path.suffix != ".txt":
            continue
        try:
            sid = check_id(path.stem, "session id")
        except UnsafePath:
            continue
        st = path.stat()
        rows.append(
            {
                "session_id": sid,
                "path": f"{CHAT_ARCHIVE_DIR}/{sid}.txt",
                "bytes": st.st_size,
                "modified": st.st_mtime,
            }
        )
    rows.sort(key=lambda r: r["modified"], reverse=True)
    return rows


def read_chat_archive(workspace: Path, session_id: str) -> str:
    sid = check_id(session_id, "session id")
    dest_dir = archive_dir(workspace)
    path = (dest_dir / f"{sid}.txt").resolve()
    if not dest_dir.is_dir() or not path.is_relative_to(dest_dir.resolve()) or not path.is_file():
        raise FileNotFoundError(sid)
    return path.read_text(encoding="utf-8")
