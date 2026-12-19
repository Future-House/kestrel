"""Associate commits with captured agent sessions through a ``Kestrel-Session`` trailer.

Live hooks record which sessions were recently active in a repository. A managed
``prepare-commit-msg`` hook appends one trailer per such session. The trailer records
an association observed by Kestrel; it does not establish that a commit contains the
bytes a session checked. Run ``python -m kestrel.integrations.git_trailers --help``.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

TRAILER = "Kestrel-Session"
ACTIVE_WINDOW = timedelta(hours=12)
_SESSIONS = "kestrel/sessions"
_HOOK = "prepare-commit-msg"
_PREVIOUS = _HOOK + ".kestrel-previous"
_MANAGED = "# kestrel-managed-git-hook v1 sha256="
_SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}")


def _git(cwd: Path, *args: str, raw: bool = False) -> str:
    output = subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    ).stdout
    # str.strip() also removes the ASCII separators used to parse git log records.
    return output if raw else output.strip()


def _git_path(cwd: Path, name: str) -> Path:
    path = Path(_git(cwd, "rev-parse", "--git-path", name))
    return path if path.is_absolute() else (cwd / path).resolve()


def record_active_session(cwd: Path, harness: str, session_id: str) -> None:
    """Mark a session active in cwd's repository only when commit trailers are installed."""
    if not _SESSION_ID.fullmatch(session_id):
        return
    directory = _git_path(cwd, _SESSIONS)
    if not directory.is_dir():
        return
    name = hashlib.sha256(f"{harness}\0{session_id}".encode()).hexdigest()[:32] + ".json"
    marker = {"harness": harness, "session_id": session_id,
              "seen_at": datetime.now(UTC).isoformat(timespec="seconds")}
    with tempfile.NamedTemporaryFile("w", dir=directory, delete=False, suffix=".tmp") as temp:
        json.dump(marker, temp)
    os.replace(temp.name, directory / name)


def active_sessions(cwd: Path, now: datetime | None = None) -> list[str]:
    """Return session IDs recorded within the active window, oldest first."""
    directory = _git_path(cwd, _SESSIONS)
    now = now or datetime.now(UTC)
    found = []
    for path in directory.glob("*.json") if directory.is_dir() else ():
        try:
            marker = json.loads(path.read_text())
            seen = datetime.fromisoformat(marker["seen_at"])
            session_id = marker["session_id"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if isinstance(session_id, str) and _SESSION_ID.fullmatch(session_id) and (
            timedelta(0) <= now - seen <= ACTIVE_WINDOW
        ):
            found.append((seen, session_id))
    return list(dict.fromkeys(session_id for _, session_id in sorted(found)))


def add_trailers(message_file: Path, cwd: Path) -> None:
    for session_id in active_sessions(cwd):
        _git(
            cwd, "interpret-trailers", "--in-place", "--if-exists", "addIfDifferent",
            "--trailer", f"{TRAILER}: {session_id}", str(message_file),
        )


def _hook_script(previous: Path) -> bytes:
    command = shlex.join([sys.executable, "-m", "kestrel.integrations.git_trailers", _HOOK])
    body = (
        f"previous={shlex.quote(str(previous))}\n"
        'if [ -x "$previous" ]; then\n  "$previous" "$@" || exit $?\nfi\n'
        f'{command} "$@" >/dev/null 2>&1 || true\n'
        "exit 0\n"
    ).encode()
    digest = hashlib.sha256(body).hexdigest()
    return b"#!/bin/sh\n" + f"{_MANAGED}{digest}\n".encode() + body


def _is_managed(content: bytes | None) -> bool:
    if content is None:
        return False
    _, _, rest = content.partition(b"\n")
    header, _, body = rest.partition(b"\n")
    prefix = _MANAGED.encode()
    return header.startswith(prefix) and header[len(prefix):] == (
        hashlib.sha256(body).hexdigest().encode()
    )


def _read(path: Path) -> bytes | None:
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError(f"Refusing to change a non-regular file at {path}.")
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _tracked(cwd: Path, path: Path) -> bool:
    try:
        root = Path(_git(cwd, "rev-parse", "--show-toplevel")).resolve()
    except subprocess.CalledProcessError:
        return False
    if not path.resolve().is_relative_to(root):
        return False
    result = subprocess.run(
        ["git", "-C", str(root), "ls-files", "--error-unmatch", str(path.resolve())],
        capture_output=True, timeout=10,
    )
    return result.returncode == 0


def manage(action: str, cwd: Path, *, apply: bool = False) -> list[str]:
    """Preview or apply install, status, or remove; return lines for the caller to show."""
    hooks = _git_path(cwd, "hooks")
    hook, previous, sessions = hooks / _HOOK, hooks / _PREVIOUS, _git_path(cwd, _SESSIONS)
    current, saved = _read(hook), _read(previous)
    managed = _is_managed(current)
    if not managed and saved is not None:
        raise ValueError(f"Found {previous} without the managed hook; inspect it and retry.")
    if current is not None and not managed and _tracked(cwd, hook):
        raise ValueError(f"Refusing to change the version-controlled hook {hook}.")
    if action == "status":
        if not managed:
            return [f"Commit session trailers: not installed ({hook})"]
        state = "up to date" if current == _hook_script(previous) else "update available"
        chained = f"; chains {previous}" if saved is not None else ""
        return [f"Commit session trailers: {state} ({hook}{chained})"]
    if action == "remove":
        if not managed:
            return [f"Commit session trailers are not installed: {hook}"]
        lines = [f"Remove the managed {_HOOK} hook at {hook}."]
        if saved is not None:
            lines.append(f"Restore the previous hook from {previous}.")
        if not apply:
            return [*lines, "Preview only. Repeat with --apply to authorize this change."]
        if _read(hook) != current:
            raise ValueError(f"Hook changed during setup at {hook}. Inspect it and retry.")
        if saved is not None:
            os.replace(previous, hook)
        else:
            hook.unlink()
        for marker in sessions.glob("*.json") if sessions.is_dir() else ():
            marker.unlink()
        if sessions.is_dir():
            sessions.rmdir()
        with contextlib.suppress(OSError):
            sessions.parent.rmdir()  # Only when Kestrel left nothing else there.
        return [*lines, "Commit session trailers removed. Existing trailers stay in history."]
    desired = _hook_script(previous)
    if current == desired:
        return [f"Commit session trailers are up to date: {hook}"]
    lines = [
        f"{'Update' if managed else 'Install'} a {_HOOK} hook at {hook}.",
        f"Add a {TRAILER} trailer for sessions active within the last "
        f"{int(ACTIVE_WINDOW.total_seconds() // 3600)} hours; the hook never blocks a commit.",
    ]
    if current is not None and not managed:
        lines.append(f"Move the existing hook to {previous} and run it first.")
    if not apply:
        return [*lines, "Preview only. Repeat with --apply to authorize this change."]
    hooks.mkdir(parents=True, exist_ok=True)
    sessions.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=hooks, prefix=".kestrel-") as staging:
        temp = Path(staging) / _HOOK
        temp.write_bytes(desired)
        temp.chmod(0o755)
        if _read(hook) != current:
            raise ValueError(f"Hook changed during setup at {hook}. Inspect it and retry.")
        if current is not None and not managed:
            os.link(hook, previous)  # Fails rather than overwrite an existing saved hook.
        temp.replace(hook)
    return [*lines, "Commit session trailers installed."]


def _trailers(cwd: Path, revisions: str) -> list[dict]:
    separator = "\x1e"
    output = _git(
        cwd, "log", "--no-color",
        f"--format=%H%x1f%cI%x1f%s%x1f%(trailers:key={TRAILER},valueonly,separator=%x1d){separator}",
        revisions, "--", raw=True,
    )
    commits = []
    for record in filter(None, (part.lstrip("\n") for part in output.split(separator))):
        sha, committed_at, subject, values = record.split("\x1f")
        sessions = [value.strip() for value in values.split("\x1d") if value.strip()]
        commits.append({"commit": sha, "committed_at": committed_at, "subject": subject,
                        "sessions": list(dict.fromkeys(sessions))})
    return commits


def _instant(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def commit_findings(record: dict, cwd: Path, revisions: str) -> list[dict]:
    """Link trailer-tagged commits to findings in the selected sessions.

    A failure is open at a commit when, in the same session, its latest finding for the
    same protocol, subject and requirement recorded at or before the commit time failed.
    Findings without a usable timestamp are reported separately as unordered.
    """
    observations = {obs["ref"]: obs for obs in record["observations"]}
    session_of = {
        ref: summary["session_id"]
        for summary in record["summaries"]
        for ref in summary["observation_refs"]
    }
    selected = {source["session_id"] for source in record["sources"]}
    commits = []
    for commit in _trailers(cwd, revisions):
        if not commit["sessions"]:
            continue
        committed = _instant(commit["committed_at"])
        latest: dict[tuple, dict] = {}
        unordered = []
        for finding in record["findings"]:
            ref = finding["observation_ref"]
            if session_of.get(ref) not in commit["sessions"]:
                continue
            at = _instant(observations.get(ref, {}).get("recorded_at"))
            if at is None or committed is None:
                unordered.append(finding["ref"])
                continue
            if at <= committed:
                key = (session_of[ref], finding["protocol"]["sha256"], finding["subject_id"],
                       finding["requirement"]["id"])
                latest[key] = finding
        commits.append({
            **commit,
            "relation": "association recorded by Kestrel; not proof of commit contents",
            "missing_sessions": [s for s in commit["sessions"] if s not in selected],
            "open_failures": [f["ref"] for f in latest.values() if f["status"] == "failed"],
            "unordered_findings": unordered,
        })
    return commits


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hook", choices=(_HOOK,))
    parser.add_argument("message_file", type=Path)
    parser.add_argument("source", nargs="?")
    parser.add_argument("commit", nargs="?")
    args = parser.parse_args()
    # A commit is never blocked by trailer bookkeeping.
    with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
        add_trailers(args.message_file, Path.cwd())


if __name__ == "__main__":
    main()
