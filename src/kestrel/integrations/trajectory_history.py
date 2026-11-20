"""Read bounded pages from a JSON trajectory without loading its history into memory."""

from __future__ import annotations

import mmap
import re
from pathlib import Path

_TOKEN = re.compile(rb"[^\x20\r\n\t]")
_STRUCTURAL = re.compile(rb'[\[\]{}"]')
_END_SCALAR = re.compile(rb"[,}\]\x20\r\n\t]")
_PREVIEW_BYTES = 4_000


def _skip_space(data: mmap.mmap, pos: int) -> int:
    match = _TOKEN.search(data, pos)
    if match is None:
        raise ValueError("Unexpected end of trajectory JSON")
    return match.start()


def _string_end(data: mmap.mmap, pos: int) -> int:
    end = pos
    while (end := data.find(b'"', end + 1)) != -1:
        before = end - 1
        while before > pos and data[before] == 92:
            before -= 1
        if (end - before) % 2 == 1:
            return end + 1
    raise ValueError("Unterminated string in trajectory JSON")


def _value_end(data: mmap.mmap, pos: int) -> int:
    token = data[pos]
    if token == 34:
        return _string_end(data, pos)
    if token not in (91, 123):
        match = _END_SCALAR.search(data, pos)
        if match is None or match.start() == pos:
            raise ValueError("Invalid trajectory JSON value")
        return match.start()
    stack = [93 if token == 91 else 125]
    pos += 1
    while stack and (match := _STRUCTURAL.search(data, pos)) is not None:
        pos = match.end()
        token = data[match.start()]
        if token == 34:
            pos = _string_end(data, match.start())
        elif token in (91, 123):
            stack.append(93 if token == 91 else 125)
            if len(stack) > 1024:
                raise ValueError("Trajectory JSON nesting limit exceeded")
        elif stack.pop() != token:
            raise ValueError("Unbalanced trajectory JSON")
    if stack:
        raise ValueError("Incomplete trajectory JSON value")
    return pos


def _history_start(data: mmap.mmap) -> int | None:
    pos = _skip_space(data, 0)
    if data[pos] != 123:
        raise ValueError("Expected trajectory JSON object")
    pos = _skip_space(data, pos + 1)
    while data[pos] != 125:
        if data[pos] != 34:
            raise ValueError("Expected trajectory JSON key")
        end = _string_end(data, pos)
        key = data[pos:end] if end - pos < 128 else None
        sep = _skip_space(data, end)
        if data[sep] != 58:
            raise ValueError("Expected trajectory JSON key separator")
        pos = _skip_space(data, sep + 1)
        if key == b'"agent_state"':
            return pos + 1 if data[pos] == 91 else None
        pos = _skip_space(data, _value_end(data, pos))
        if data[pos] == 125:
            break
        if data[pos] != 44:
            raise ValueError("Expected trajectory JSON item separator")
        pos = _skip_space(data, pos + 1)
    return None


def read_history_page(path: Path, *, offset: int, limit: int) -> dict:
    if offset < 0 or not 1 <= limit <= 25:
        raise ValueError("Invalid history page")
    states = []
    with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
        start = _history_start(data)
        if start is None:
            return {"offset": offset, "states": states, "next_offset": None}
        pos = _skip_space(data, start)
        index = 0
        while data[pos] != 93:
            if len(states) == limit:
                return {"offset": offset, "states": states, "next_offset": index}
            end = _value_end(data, pos)
            if index >= offset:
                size = end - pos
                preview = data[pos : min(end, pos + _PREVIEW_BYTES)].decode(
                    "utf-8", errors="replace"
                )
                states.append(
                    {
                        "index": index,
                        "bytes": size,
                        "preview": preview,
                        "truncated": size > _PREVIEW_BYTES,
                    }
                )
            index += 1
            pos = _skip_space(data, end)
            if data[pos] == 93:
                break
            if data[pos] != 44:
                raise ValueError("Expected trajectory state separator")
            pos = _skip_space(data, pos + 1)
    return {"offset": offset, "states": states, "next_offset": None}
