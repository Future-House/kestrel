"""Local files an AUT may upload.

Paths and display names only — never file bytes in git or prompts.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from functools import partial
from pathlib import Path
from threading import RLock
from typing import Any

from kestrel.models import TaskInput

# Stripped from Edison/Kosmos chat text so paths are not stuffed into the model prompt.
QUERY_CONTEXT_SKIP = frozenset({"attachments", "kestrel_attachments", "data_storage_ids"})

_EDISON_UPLOAD_MODULE = "edison_client.clients.data_storage_methods"
_EDISON_UPLOAD_LOCK = RLock()


def query_context(task: TaskInput) -> dict[str, Any]:
    return {k: v for k, v in dict(task.context).items() if k not in QUERY_CONTEXT_SKIP}


def resolve_attachment_path(
    path: Path | str,
    bases: Sequence[Path | str] | None = None,
) -> Path:
    """Prefer an existing file: as given, then each base directory."""
    raw = Path(path)
    candidates = [raw]
    if not raw.is_absolute():
        for base in bases or []:
            candidates.append(Path(base) / raw)
    for cand in candidates:
        if cand.is_file():
            return cand
    return raw


def _one(item: Any, *, bases: Sequence[Path | str] | None = None) -> tuple[str, Path] | None:
    if item is None:
        return None
    if isinstance(item, (str, Path)):
        path = resolve_attachment_path(item, bases)
        return path.name, path
    if isinstance(item, dict):
        raw = item.get("path") or item.get("file_path")
        if not raw:
            return None
        path = resolve_attachment_path(str(raw), bases)
        name = str(item.get("name") or item.get("display_name") or path.name)
        return name, path
    return None


def normalize_attachments(
    *groups: Any,
    bases: Sequence[Path | str] | None = None,
) -> list[tuple[str, Path]]:
    """Stable (display_name, path) pairs. Last name wins on duplicate display names."""
    by_name: dict[str, Path] = {}
    for group in groups:
        if group is None:
            continue
        if isinstance(group, (str, Path, dict)):
            group = [group]
        for item in group:
            parsed = _one(item, bases=bases)
            if parsed is None:
                continue
            name, path = parsed
            by_name[name] = path
    return [(name, by_name[name]) for name in by_name]


def attachments_from_task(
    task: TaskInput,
    *,
    bases: Sequence[Path | str] | None = None,
) -> list[tuple[str, Path]]:
    ctx = dict(task.context)
    return normalize_attachments(
        ctx.get("attachments") or ctx.get("kestrel_attachments"),
        bases=bases,
    )


def data_storage_ids_from_task(task: TaskInput) -> list[str]:
    raw = task.context.get("data_storage_ids")
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        text = str(item).strip()
        if text:
            out.append(text)
    return out


def _store_attachment(fn: Any, **kwargs: Any) -> Any:
    # The Edison SDK has no progress flag on store_file_content. Scope the override to
    # its upload progress factory, so warnings and errors still reach stderr.
    if getattr(fn, "__module__", None) != _EDISON_UPLOAD_MODULE:
        return fn(**kwargs)
    sdk = sys.modules[_EDISON_UPLOAD_MODULE]
    with _EDISON_UPLOAD_LOCK:
        progress = getattr(sdk, "tqdm", None)
        if progress is None or (sys.stderr is not None and sys.stderr.isatty()):
            return fn(**kwargs)
        sdk.tqdm = partial(progress, disable=True)
        try:
            return fn(**kwargs)
        finally:
            sdk.tqdm = progress


def upload_attachments(
    client: Any,
    project_id: str,
    files: list[tuple[str, Path]],
) -> list[dict[str, Any]]:
    """Call duck-typed ``store_file_content``. Returns id/name/bytes records, not file bodies."""
    fn = getattr(client, "store_file_content", None)
    if files and not callable(fn):
        raise RuntimeError("client has no store_file_content; cannot upload attachments")
    records: list[dict[str, Any]] = []
    for name, path in files:
        if not path.is_file():
            raise FileNotFoundError(f"attachment not found: {path}")
        result = _store_attachment(fn, name=name, file_path=path, project_id=project_id)
        dsid = None
        if result is None:
            pass
        elif isinstance(result, dict):
            ds = result.get("data_storage") or result
            dsid = ds.get("id") if isinstance(ds, dict) else result.get("id")
        else:
            ds = getattr(result, "data_storage", None)
            dsid = getattr(ds, "id", None) if ds is not None else getattr(result, "id", None)
        records.append(
            {
                "name": name,
                "bytes": path.stat().st_size,
                "data_storage_id": str(dsid) if dsid else None,
            }
        )
    return records
