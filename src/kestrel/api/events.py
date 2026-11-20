"""Workspace events: an in-process bus plus a polling file watcher (no extra dependency).

The watcher notices *every* change to workspace files, whoever made it (this server, an agent, an
editor, the CLI) and publishes ``file_changed {path, sha256, by}``; ``by`` is ``"api"`` only when
the new content is exactly what this server just wrote. Each observed version is also snapshotted
into ``kestrel.api.history`` so "changed since last seen/approved" has a baseline. Background-job
progress (``runs/<id>/status.json``) is published as ``job_status``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
from pathlib import Path
from typing import Any

from kestrel.api.files import sha256_bytes
from kestrel.api.history import MAX_SNAPSHOT_BYTES, HistoryStore
from kestrel.api.workspace import READABLE_TOP, Workspace

TRACKED_SUFFIXES = {".yaml", ".yml", ".json", ".jsonl", ".md"}


async def next_event(
    queue: asyncio.Queue[dict[str, Any]], shutdown: asyncio.Event, timeout: float
) -> dict[str, Any] | None:
    """Wait for an event, a heartbeat deadline, or server shutdown."""
    get = asyncio.create_task(queue.get())
    stop = asyncio.create_task(shutdown.wait())
    try:
        done, _ = await asyncio.wait(
            (get, stop), timeout=timeout, return_when=asyncio.FIRST_COMPLETED
        )
        if stop in done:
            return None
        if get in done:
            return get.result()
        raise TimeoutError
    finally:
        for task in (get, stop):
            if not task.done():
                task.cancel()
        await asyncio.gather(get, stop, return_exceptions=True)


class EventBus:
    """Thread-safe fan-out to asyncio subscribers (each bound to its own loop)."""

    def __init__(self) -> None:
        self._subs: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = []
        self._lock = threading.Lock()

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=1000)
        with self._lock:
            self._subs.append((asyncio.get_running_loop(), q))
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._subs = [(lp, x) for lp, x in self._subs if x is not q]

    def publish(self, event: dict[str, Any]) -> None:
        with self._lock:
            subs = list(self._subs)
        for loop, q in subs:
            with contextlib.suppress(RuntimeError):  # loop closed
                loop.call_soon_threadsafe(_put_nowait, q, event)

    @property
    def n_subscribers(self) -> int:
        return len(self._subs)


def _put_nowait(q: asyncio.Queue[dict[str, Any]], event: dict[str, Any]) -> None:
    with contextlib.suppress(asyncio.QueueFull):  # a stuck client must not block the server
        q.put_nowait(event)


class WorkspaceWatcher:
    def __init__(
        self,
        ws: Workspace,
        bus: EventBus,
        history: HistoryStore,
        poll_s: float = 0.7,
    ) -> None:
        self.ws = ws
        self.bus = bus
        self.history = history
        self.poll_s = poll_s
        self._files: dict[str, tuple[int, int, str]] = {}  # rel -> (mtime_ns, size, sha)
        self._jobs: dict[str, tuple[int, int]] = {}
        self._job_state: dict[str, str] = {}
        self._api: dict[str, str] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._primed = False
        self._scan_lock = threading.RLock()

    @contextlib.contextmanager
    def write_section(self):
        """Hold while writing + ``mark_api_write`` so a scan never sees the write unmarked."""
        with self._scan_lock:
            yield

    # -------------------------------------------------------------- API-write attribution
    def mark_api_write(self, *paths: Path) -> None:
        """Remember what this server just wrote so the watcher can label it ``by: api``."""
        with self._lock:
            for p in paths:
                if p.is_file():
                    self._api[self.ws.rel(p)] = sha256_bytes(p.read_bytes())

    # -------------------------------------------------------------- scanning
    def _iter_files(self) -> list[Path]:
        out: list[Path] = [self.ws.root / "workspace.yaml"]
        for top in READABLE_TOP:
            d = self.ws.root / top
            if d.is_dir():
                out += [
                    p
                    for p in d.rglob("*")
                    if p.is_file()
                    and p.suffix in TRACKED_SUFFIXES
                    and "__pycache__" not in p.parts
                    and not any(part.startswith(".") for part in p.relative_to(d).parts)
                ]
        return [p for p in out if p.is_file()]

    def scan_once(self) -> list[dict[str, Any]]:
        with self._scan_lock:
            return self._scan_once()

    def _scan_once(self) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        seen: set[str] = set()
        for p in self._iter_files():
            rel = self.ws.rel(p)
            seen.add(rel)
            try:
                st = p.stat()
            except OSError:
                continue
            prev = self._files.get(rel)
            if prev and prev[0] == st.st_mtime_ns and prev[1] == st.st_size:
                continue
            try:
                data = p.read_bytes()
            except OSError:
                continue
            sha = sha256_bytes(data)
            self._files[rel] = (st.st_mtime_ns, st.st_size, sha)
            if prev is not None and prev[2] == sha:
                continue  # touched, content identical
            if not self._primed:
                continue  # first pass only establishes the baseline
            with self._lock:
                by = "api" if self._api.pop(rel, None) == sha else "external"
            if len(data) <= MAX_SNAPSHOT_BYTES:
                self.history.record(rel, data, by=by)
            events.append({"type": "file_changed", "path": rel, "sha256": sha, "by": by})
        for rel in [r for r in self._files if r not in seen]:
            del self._files[rel]
            if self._primed:
                events.append(
                    {"type": "file_changed", "path": rel, "sha256": None, "by": "external"}
                )
        events += self._scan_jobs()
        self._primed = True
        for e in events:
            self.bus.publish(e)
        return events

    def _scan_jobs(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        d = self.ws.runs_dir
        if not d.is_dir():
            return out
        for rd in d.iterdir():
            sp = rd / "status.json"
            if not sp.is_file() or rd.name.startswith("."):
                continue
            try:
                st = sp.stat()
                key = (st.st_mtime_ns, st.st_size)
                if self._jobs.get(rd.name) == key:
                    continue
                self._jobs[rd.name] = key
                state = json.loads(sp.read_text(encoding="utf-8")).get("state")
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(state, str) and self._job_state.get(rd.name) != state:
                self._job_state[rd.name] = state
                if self._primed:
                    out.append({"type": "job_status", "run_id": rd.name, "state": state})
        return out

    # -------------------------------------------------------------- thread
    def start(self) -> None:
        if self._thread is not None:
            return
        self.scan_once()  # prime synchronously so changes after start are never missed
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="kestrel-watcher", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(self.poll_s):
            with contextlib.suppress(Exception):  # a bad file must not kill the watcher
                self.scan_once()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
