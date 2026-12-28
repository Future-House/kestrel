"""Passively review native local session stores without project enrollment."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path
from typing import Annotated

import typer

from kestrel.api.files import atomic_write_text
from kestrel.installation import _agent_dir
from kestrel.integrations.antigravity_session import read_antigravity_session
from kestrel.integrations.claude_session import read_claude_session
from kestrel.integrations.codex_session import read_codex_session
from kestrel.integrations.gemini_session import _config as gemini_config
from kestrel.integrations.gemini_session import read_gemini_sessions
from kestrel.integrations.opencode_session import read_opencode_database
from kestrel.integrations.pi_session import read_pi_session
from kestrel.models.observation import ObservedSession
from kestrel.reports.protocol_review import write_review


@dataclass(frozen=True)
class Store:
    harness: str
    root: Path
    pattern: str | None
    read: Callable[[Path], ObservedSession | list[ObservedSession]]


def local_stores() -> list[Store]:
    home = Path.home()
    codex = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    claude = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude")
    pi = Path(os.environ.get("PI_CODING_AGENT_SESSION_DIR") or _agent_dir() / "sessions")
    data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share")
    opencode = Path(os.environ.get("OPENCODE_DB") or data / "opencode" / "opencode.db")
    return [
        Store("Codex", codex / "sessions", "**/rollout-*.jsonl", read_codex_session),
        Store("Codex", codex / "archived_sessions", "**/rollout-*.jsonl", read_codex_session),
        Store("Claude Code", claude / "projects", "*/*.jsonl", read_claude_session),
        Store("Claude Code", claude / "projects", "*/*/subagents/agent-*.jsonl",
              read_claude_session),
        Store("Pi", pi, "**/*.jsonl", read_pi_session),
        Store("Gemini CLI", gemini_config() / "tmp", "*/chats/session-*.jsonl",
              lambda path: read_gemini_sessions([path], separate=True)),
        Store("Antigravity", home / ".gemini" / "antigravity" / "brain",
              "*/.system_generated/logs/transcript*.jsonl", read_antigravity_session),
        Store("Antigravity", home / ".gemini" / "antigravity-cli" / "brain",
              "*/.system_generated/logs/transcript*.jsonl", read_antigravity_session),
        Store("Antigravity", home / ".gemini" / "antigravity-ide" / "brain",
              "*/.system_generated/logs/transcript*.jsonl", read_antigravity_session),
        Store("OpenCode", opencode, None, read_opencode_database),
    ]


@dataclass(frozen=True)
class Captured:
    version: tuple
    sessions: list[ObservedSession]
    issue: str | None = None


def _fingerprint(path: Path) -> tuple:
    metadata = path.stat()
    info = [(metadata.st_ino, metadata.st_size, metadata.st_mtime_ns, metadata.st_ctime_ns)]
    sidecars = [
        path.with_suffix(".kestrel"), path.with_suffix(".meta.json"), Path(str(path) + "-wal"),
    ]
    if path.name == "transcript_full.jsonl":
        canonical = path.with_name("transcript.kestrel")
        if canonical not in sidecars:
            sidecars.append(canonical)
    if path.name.startswith("rollout-"):
        sidecars.append(path.with_suffix(".kestrel") / "handoffs")
    for sidecar in sidecars:
        if sidecar.is_symlink() or sidecar.parent.is_symlink():
            continue
        files = (
            [*sidecar.glob("*.json"), *sidecar.glob("*.warned")]
            if sidecar.is_dir()
            else [sidecar]
        )
        for file in sorted(files):
            if file.is_symlink():
                continue
            try:
                attrs = file.stat()
            except FileNotFoundError:
                continue
            info.append((
                str(file.relative_to(path.parent)), attrs.st_ino, attrs.st_size, attrs.st_mtime_ns,
            ))
    return tuple(info)


def _private_projection(session: ObservedSession) -> ObservedSession:
    return replace(session, observations=[
        obs.model_copy(update={"tool_command": None, "tool_path": None, "advisory": None})
        for obs in session.observations
    ])


def _verification_count(session: ObservedSession) -> int:
    return sum(1 for obs in session.observations if obs.kind == "verification")


def _latest_prefix(left: ObservedSession, right: ObservedSession) -> ObservedSession | None:
    if left.source_format != right.source_format:
        return None
    if left.source_prefix_sha256 == right.source_prefix_sha256:
        return right if _verification_count(right) > _verification_count(left) else left
    if left.source_format != "codex_rollout/v1" or left.complete_lines == right.complete_lines:
        return None
    short, long = sorted((left, right), key=lambda item: item.complete_lines)
    digest = hashlib.sha256()
    try:
        with Path(long.source_path).open("rb") as stream:
            for line in islice(stream, short.complete_lines):
                digest.update(line)
    except OSError:
        return None
    return long if digest.hexdigest() == short.source_prefix_sha256 else None


def refresh(
    stores: list[Store], prior: dict[Path, Captured],
) -> tuple[list[ObservedSession], dict, dict[Path, Captured]]:
    captured: dict[Path, Captured] = {}
    overview: dict[str, dict] = {}
    unavailable: list[dict] = []
    groups: dict[str, list[ObservedSession]] = {}
    for store in stores:
        row = overview.setdefault(store.harness, {
            "harness": store.harness, "stores_found": 0,
            "sources": 0, "sessions": 0, "observations": 0, "unavailable": 0,
        })
        try:
            root = store.root.expanduser().resolve(strict=True)
            if store.pattern:
                candidates = sorted(root.glob(store.pattern)) if root.is_dir() else []
            else:
                candidates = [root]
            row["stores_found"] += 1
        except FileNotFoundError:
            continue
        except OSError:
            row["unavailable"] += 1
            unavailable.append({"harness": store.harness, "path": str(store.root),
                                "reason": "source directory unavailable"})
            continue
        for path in candidates:
            if (
                path in captured or path.resolve() != path
                or (
                    store.harness == "Antigravity"
                    and (
                        path.name not in {"transcript.jsonl", "transcript_full.jsonl"}
                        or (
                            path.name == "transcript.jsonl"
                            and path.with_name("transcript_full.jsonl").is_file()
                        )
                    )
                )
            ):
                continue
            row["sources"] += 1
            earlier = prior.get(path)
            version = ()
            try:
                if not stat.S_ISREG(path.stat().st_mode):
                    raise ValueError("Session source is not a regular file.")
                version = _fingerprint(path)
                if earlier and earlier.version == version:
                    item = earlier
                else:
                    read = store.read(path)
                    sessions = read if isinstance(read, list) else [read]
                    item = Captured(version, [_private_projection(s) for s in sessions])
            except (OSError, ValueError, sqlite3.Error, TypeError, AttributeError, OverflowError):
                item = Captured(
                    version, earlier.sessions if earlier else [], "unreadable or unsupported",
                )
            captured[path] = item
            if item.issue:
                row["unavailable"] += 1
                unavailable.append({"harness": store.harness, "path": str(path),
                                    "reason": item.issue})
            groups.setdefault(store.harness, []).extend(item.sessions)
    by_id: dict[str, ObservedSession] = {}
    collisions = set()
    for harness, sessions in groups.items():
        for session in sessions:
            prev = by_id.get(session.session_id)
            latest = _latest_prefix(prev, session) if prev else session
            if latest is not None:
                by_id[session.session_id] = latest
            else:
                collisions.add(session.session_id)
                overview[harness]["unavailable"] += 1
                unavailable.append({"harness": harness, "path": session.source_path,
                                    "reason": "conflicting session snapshots"})
    candidates_by_harness: list[tuple[str, ObservedSession]] = []
    for harness, sessions in groups.items():
        for session in sessions:
            identity = session.session_id
            if identity in collisions or by_id.get(identity) is not session:
                continue
            by_id.pop(identity)
            candidates_by_harness.append((harness, session))
    by_content: dict[tuple[str, str, str], ObservedSession] = {}
    passthrough: list[tuple[str, ObservedSession]] = []
    for harness, session in candidates_by_harness:
        if session.complete_lines > 0 and session.source_prefix_sha256:
            content_key = (harness, session.source_format, session.source_prefix_sha256)
            winner = by_content.get(content_key)
            if winner is None:
                by_content[content_key] = session
            elif _verification_count(session) > _verification_count(winner):
                overview[harness]["unavailable"] += 1
                unavailable.append({
                    "harness": harness,
                    "path": winner.source_path,
                    "reason": "duplicate transcript copy",
                })
                by_content[content_key] = session
            else:
                overview[harness]["unavailable"] += 1
                unavailable.append({
                    "harness": harness,
                    "path": session.source_path,
                    "reason": "duplicate transcript copy",
                })
        else:
            passthrough.append((harness, session))
    selected = []
    for (harness, _, _), session in by_content.items():
        selected.append(session)
        overview[harness]["sessions"] += session.parent_session_id is None
        overview[harness]["observations"] += len(session.observations)
    for harness, session in passthrough:
        selected.append(session)
        overview[harness]["sessions"] += session.parent_session_id is None
        overview[harness]["observations"] += len(session.observations)
    # Cumulative usage records close a transcript without a timestamp of their own.
    selected.sort(key=lambda item: next(
        (obs.recorded_at for obs in reversed(item.observations) if obs.kind != "session_usage"), "",
    ) or "", reverse=True)
    return selected, {"stores": list(overview.values()), "unavailable": unavailable}, captured


def watch_sessions(
    out: Annotated[Path, typer.Option(help="Private directory for the rolling dashboard.")],
    once: Annotated[bool, typer.Option(help="Capture a single snapshot and exit.")] = False,
    interval: Annotated[float, typer.Option(min=1, help="Seconds between scans.")] = 30,
) -> None:
    """Review local harness session stores continuously, with no project hooks."""
    try:
        import fcntl

        out = Path(os.path.abspath(out.expanduser()))
        if out.resolve() != out:
            raise ValueError("Choose an output directory without symlinks.")
        out.mkdir(mode=0o700, parents=True, exist_ok=True)
        if out.stat().st_mode & 0o077:
            raise ValueError("Choose a private output directory with mode 0700.")
        lock = out / ".kestrel-session-watch"
        if not lock.exists() and any(out.iterdir()):
            raise ValueError("Choose a new directory for the session watch.")
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("A session watcher already owns this directory.") from exc
            cached: dict[Path, Captured] = {}
            last = None
            while True:
                sessions, status, updated = refresh(local_stores(), cached)
                if once or status != last or updated != cached:
                    last = status
                    snapshot = {**status, "observed_at": datetime.now(UTC).isoformat()}
                    write_review(
                        out / "review.html", observed_sessions=sessions,
                        label="Local harness observation",
                        capture={key: snapshot[key] for key in ("stores", "observed_at")},
                        replace_snapshot=True,
                    )
                    atomic_write_text(out / "capture.json", json.dumps(snapshot, indent=2) + "\n")
                    count = sum(row["sessions"] for row in status["stores"])
                    typer.echo(f"{count} saved sessions. Dashboard {out / 'review.html'}")
                cached = updated
                if once:
                    break
                time.sleep(interval)
    except KeyboardInterrupt:
        return
    except (OSError, ValueError, ImportError) as exc:
        typer.echo(f"Kestrel: {exc}", err=True)
        raise typer.Exit(1) from exc
