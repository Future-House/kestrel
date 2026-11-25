"""Snapshot history: content-addressed copies of workspace files, the baseline for diffs.

Layout: ``<ws>/.kestrel/history/objects/<sha256-hex>`` (raw bytes) and ``index.jsonl`` (append-only
records ``{ts, path, sha256, by, label}``). Labels:

- ``seen``: the user opened this version in a panel (set via the API),
- ``approved``: a scientific approval was recorded on this version (set by the approval service,
  so CLI approvals count the same as API approvals),
- ``null``: observed (API write, or external edit seen by the watcher).

"Changed since last approved/seen" = diff against the newest entry of that label for the path.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kestrel.api.files import atomic_write_bytes, sha256_bytes

LABELS = ("seen", "approved")
MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024
_INDEX_LOCK = threading.Lock()


@dataclass(frozen=True)
class Snapshot:
    ts: str
    path: str
    sha256: str
    by: str
    label: str | None

    def to_json(self) -> dict[str, Any]:
        return {
            "ts": self.ts,
            "path": self.path,
            "sha256": self.sha256,
            "by": self.by,
            "label": self.label,
        }


def find_workspace_root(path: str | Path) -> Path | None:
    p = Path(path).resolve()
    for cand in (p, *p.parents):
        if (cand / "workspace.yaml").is_file():
            return cand
    return None


class HistoryStore:
    def __init__(self, workspace_root: str | Path) -> None:
        self.root = Path(workspace_root).resolve()
        self.dir = self.root / ".kestrel" / "history"
        self.objects = self.dir / "objects"
        self.index = self.dir / "index.jsonl"

    def _object(self, sha256: str) -> Path:
        hexpart = sha256.removeprefix("sha256:")
        if len(hexpart) != 64 or any(c not in "0123456789abcdef" for c in hexpart):
            raise ValueError("invalid sha256")
        return self.objects / hexpart

    def entries(self, path: str | None = None) -> list[Snapshot]:
        if not self.index.is_file():
            return []
        out = []
        for line in self.index.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                d = json.loads(line)
                s = Snapshot(d["ts"], d["path"], d["sha256"], d["by"], d.get("label"))
            except (json.JSONDecodeError, KeyError):
                continue  # a torn/foreign line must not break history
            if path is None or s.path == path:
                out.append(s)
        return out

    def record(
        self, rel_path: str, data: bytes, by: str, label: str | None = None
    ) -> Snapshot | None:
        """Store ``data`` and index it. No-op duplicate of the newest entry for (path, label)."""
        if len(data) > MAX_SNAPSHOT_BYTES:
            return None
        if label is not None and label not in LABELS:
            raise ValueError(f"unknown label {label!r}")
        sha = sha256_bytes(data)
        obj = self._object(sha)
        with _INDEX_LOCK:
            if not obj.exists():
                atomic_write_bytes(obj, data)
            mine = self.entries(rel_path)
            if label is None and mine and mine[-1].sha256 == sha:
                return mine[-1]  # already known (e.g. just recorded as approved)
            last = next((e for e in reversed(mine) if e.label == label), None)
            if last is not None and last.sha256 == sha and mine[-1].sha256 == sha:
                return last
            snap = Snapshot(dt.datetime.now(dt.UTC).isoformat(), rel_path, sha, by, label)
            self.dir.mkdir(parents=True, exist_ok=True)
            with self.index.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(snap.to_json()) + "\n")
        return snap

    def read(self, sha256: str) -> bytes | None:
        try:
            p = self._object(sha256)
        except ValueError:
            return None
        return p.read_bytes() if p.is_file() else None

    def has(self, rel_path: str, sha256: str) -> bool:
        return any(e.sha256 == sha256 for e in self.entries(rel_path))

    def baseline(self, rel_path: str, label: str) -> Snapshot | None:
        if label not in LABELS:
            raise ValueError(f"unknown label {label!r}")
        return next((e for e in reversed(self.entries(rel_path)) if e.label == label), None)

    def previous(self, rel_path: str, current_sha: str) -> Snapshot | None:
        """Newest snapshot of the path whose content differs from ``current_sha``."""
        return next((e for e in reversed(self.entries(rel_path)) if e.sha256 != current_sha), None)

    def recent(self, limit: int = 30) -> list[Snapshot]:
        """Most recent index entries over all paths (for 'recent changes')."""
        return list(reversed(self.entries()))[:limit]


def record_approved_snapshot(file_path: str | Path, actor: str) -> None:
    """If ``file_path`` is inside a workspace, snapshot its current content as 'approved'."""
    p = Path(file_path).resolve()
    ws = find_workspace_root(p)
    if ws is None or not p.is_file():
        return
    HistoryStore(ws).record(
        p.relative_to(ws).as_posix(), p.read_bytes(), by=actor, label="approved"
    )
