"""Ask the bundled Node program how a folder's Python code fits together."""

from __future__ import annotations

import itertools
import json
import os
import shutil
import subprocess
import sys
import threading
from concurrent.futures import Future
from concurrent.futures import TimeoutError as Late
from pathlib import Path
from typing import Any

ASSETS = Path(__file__).parent / "assets"
METHODS = {"workspace": 0, "project": 1, "file": 2, "symbol": 2, "version": 0}
ANSWER_SECONDS = 60.0
OPEN_AT_ONCE = 2  # Each folder runs a parser and a language server.


class CodeError(ValueError):
    """The code map cannot answer."""


class _Engine:
    def __init__(self, folder: Path):
        node = shutil.which("node")
        if node is None:
            raise CodeError("The code map needs Node.js 20 or later on your PATH.")
        search = os.pathsep.join((str(Path(sys.executable).parent), os.environ.get("PATH", "")))
        self._process = subprocess.Popen(
            [node, str(ASSETS / "engine.js"), str(folder), shutil.which("ty", path=search) or "ty"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8",
        )
        self._waiting: dict[int, Future] = {}
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()

    @property
    def alive(self) -> bool:
        return self._process.poll() is None

    def _read(self) -> None:
        for line in self._process.stdout:
            answer = json.loads(line)
            if waiter := self._waiting.pop(answer["id"], None):
                waiter.set_result(answer)
        with self._lock:
            for waiter in self._waiting.values():
                waiter.set_result({"error": "The code map's engine stopped."})
            self._waiting.clear()

    def ask(self, method: str, args: list[str]) -> Any:
        waiter: Future = Future()
        with self._lock:
            number = next(self._ids)
            self._waiting[number] = waiter
            try:
                print(json.dumps({"id": number, "method": method, "args": args}),
                      file=self._process.stdin, flush=True)
            except OSError as error:
                self._waiting.pop(number, None)
                raise CodeError("The code map's engine stopped.") from error
        try:
            answer = waiter.result(ANSWER_SECONDS)
        except Late as error:
            raise CodeError("The code map's engine did not answer in time.") from error
        if "error" in answer:
            raise CodeError(answer["error"])
        return answer["result"]

    def close(self) -> None:
        self._process.stdin.close()  # The engine stops its language server and exits.
        try:
            self._process.wait(5)
        except subprocess.TimeoutExpired:
            self._process.kill()


class CodeMaps:
    """Keeps an engine for each of the folders used last."""

    def __init__(self) -> None:
        self._engines: dict[Path, _Engine] = {}
        self._lock = threading.Lock()

    def ask(self, folder: Path, method: str, args: list[str]) -> Any:
        if METHODS.get(method) != len(args):
            raise CodeError("The code map has no such question.")
        if not folder.is_dir():
            raise CodeError(f"{folder} no longer exists.")
        with self._lock:
            engine = self._engines.pop(folder, None)
            if engine is None or not engine.alive:
                engine = _Engine(folder)
            self._engines[folder] = engine  # Last in the order is the one used last.
            while len(self._engines) > OPEN_AT_ONCE:
                self._engines.pop(next(iter(self._engines))).close()
        return engine.ask(method, args)

    def close(self) -> None:
        with self._lock:
            while self._engines:
                self._engines.popitem()[1].close()
