#!/usr/bin/env python3
"""A fake `pi --mode rpc` for tests: replays a recorded JSONL script. No model, no network.

Usage (as the engine's pi command): ``python fake_pi.py <script.jsonl> [pi args...]``.

Script format: a stream of JSON objects (a step may span lines; ``#`` lines are comments),
each a step ``{"expect": <command type>, "emit": [...]}``.
When a command of that type arrives on stdin, the next unconsumed step for that type is played:
every record in ``emit`` is written to stdout (LF-terminated JSON). Placeholders inside records:
``"$id"`` -> the command's id. Special emit records: ``{"_sleep": seconds}``,
``{"_exit": code}``, ``{"_raw": "text"}`` (stray stdout), ``{"_write": {"path":..., "text":...}}``
(a side effect inside the working directory, standing in for a tool that edits a file).
If a command type has no step left, ``get_session_stats`` answers from ``$FAKE_PI_COST`` and any
other command gets a failing response. argv and selected env are written to ``$FAKE_PI_RECORD``.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path


def main() -> None:
    with contextlib.suppress(Exception):
        sys.stdout.reconfigure(line_buffering=True)
    script = Path(sys.argv[1])
    steps: dict[str, list[dict]] = defaultdict(list)
    text = "\n".join(
        ln for ln in script.read_text().splitlines() if not ln.lstrip().startswith("#")
    )
    dec, i = json.JSONDecoder(), 0
    while i < len(text):
        if text[i].isspace():
            i += 1
            continue
        step, i = dec.raw_decode(text, i)  # steps may span several lines
        steps[step["expect"]].append(step)
    rec = os.environ.get("FAKE_PI_RECORD")
    if rec:
        Path(rec).write_text(
            json.dumps(
                {
                    "argv": sys.argv[2:],
                    "cwd": os.getcwd(),
                    "env": {
                        k: os.environ.get(k)
                        for k in (
                            "KESTREL_AGENT_SESSION",
                            "KESTREL_CHAT_POLICY",
                            "ANTHROPIC_API_KEY",
                        )
                    },
                }
            )
        )
    out = sys.stdout

    def emit(rec: dict, cmd: dict) -> None:
        if "_sleep" in rec:
            time.sleep(rec["_sleep"])
            return
        if "_exit" in rec:
            out.flush()
            os._exit(rec["_exit"])
        if "_raw" in rec:
            out.write(rec["_raw"] + "\n")
            out.flush()
            return
        if "_write" in rec:
            p = Path(os.getcwd()) / rec["_write"]["path"]
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(rec["_write"]["text"])
            return
        text = json.dumps(rec).replace('"$id"', json.dumps(cmd.get("id")))
        out.write(text + "\n")
        out.flush()

    for raw in sys.stdin.buffer:
        try:
            cmd = json.loads(raw)
        except json.JSONDecodeError:
            continue
        kind = cmd.get("type")
        queue = steps.get(kind)
        if queue:
            for r in queue.pop(0)["emit"]:
                emit(r, cmd)
        elif kind == "get_session_stats":
            emit(
                {
                    "id": "$id",
                    "type": "response",
                    "command": kind,
                    "success": True,
                    "data": {"cost": float(os.environ.get("FAKE_PI_COST", "0.01"))},
                },
                cmd,
            )
        elif kind == "extension_ui_response":
            pass
        else:
            emit(
                {
                    "id": "$id",
                    "type": "response",
                    "command": kind,
                    "success": False,
                    "error": f"unexpected command {kind} (no step left)",
                },
                cmd,
            )


if __name__ == "__main__":
    main()
