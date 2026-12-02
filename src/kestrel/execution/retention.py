"""Catalog and explicitly prune terminal diagnostic acquisitions."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from kestrel.execution.batch import GROUPED_RUN_GLOB, SKIPPED_PREFIX
from kestrel.models.batch import BatchRun


def _read_batch(path: Path) -> BatchRun | None:
    try:
        return BatchRun.model_validate_json((path / "batch.json").read_bytes())
    except (OSError, ValueError):
        return None


def acquisitions(root: Path) -> list[dict]:
    root = root.resolve()
    records = []
    for path in sorted(root.glob(GROUPED_RUN_GLOB)):
        if not path.is_dir() or path.resolve() != path:
            continue
        batch = _read_batch(path)
        records.append(
            {
                "path": str(path),
                "state": batch.acquisition_state or "unclassified" if batch else "unclassified",
                "reason": batch.stopped_reason if batch else "batch index missing or unreadable",
                "observed_usd": batch.spent_usd if batch else None,
                "indexed_attempts": len(batch.items) if batch else None,
            }
        )
    return records


def _path_strings(value):
    if isinstance(value, str):
        if "/" in value and "\n" not in value and "\x00" not in value:
            yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            if key != "path_migration":  # Historical locations are not dependencies.
                yield from _path_strings(key)
                yield from _path_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _path_strings(item)


def _references(root: Path, target: Path) -> tuple[list[str], list[str]]:
    dependents, unreadable = [], []
    candidates = {
        p for name in ("manifest.json", "batch.json", "registration.json") for p in root.rglob(name)
    }
    for p in sorted(candidates):
        if p.is_relative_to(target) or p.resolve() != p:
            continue
        try:
            data = json.loads(p.read_bytes())
            bases = (p.parent, root, root.parent)
            if any(
                (base / s).resolve().is_relative_to(target)
                for s in _path_strings(data)
                for base in bases
            ):
                dependents.append(str(p))
        except (OSError, ValueError, RecursionError, RuntimeError):
            unreadable.append(str(p))
    return dependents, unreadable


def prune_plan(root: Path, path: Path) -> dict:
    root = root.resolve()
    target = path.absolute()
    if target.resolve() != target or not target.is_relative_to(root):
        raise ValueError("Acquisition path must be inside the results root and cannot use symlinks")
    parts = target.relative_to(root).parts
    if len(parts) != 6 or parts[::2] != ("projects", "experiments", "runs") or not target.is_dir():
        raise ValueError("Specify one grouped acquisition directory under the results root")
    batch = _read_batch(target)
    if batch is None or batch.acquisition_state != "diagnostic":
        raise ValueError("Only acquisitions finalized as diagnostic are eligible for pruning")
    dependents, unreadable = _references(root, target)
    inventory = []
    for item in sorted(target.rglob("*")):
        if item.is_symlink():
            raise ValueError("Cannot prune an acquisition containing symlinks")
        stat = item.stat()
        inventory.append((str(item.relative_to(target)), stat.st_size, stat.st_mtime_ns))
    plan = {
        "path": str(target),
        "observed_usd": batch.spent_usd,
        "attempts_without_posted_cost": sum(
            r.cost_amount is None and not r.status.startswith(SKIPPED_PREFIX) for r in batch.items
        ),
        "dependents": dependents,
        "unreadable_records": unreadable,
        "entries": len(inventory),
    }
    plan["approval_sha256"] = hashlib.sha256(
        json.dumps([plan, inventory], sort_keys=True).encode()
    ).hexdigest()
    return plan


def prune(root: Path, path: Path, approval: str) -> Path:
    plan = prune_plan(root, path)
    if plan["dependents"] or plan["unreadable_records"]:
        raise ValueError("Cannot prune while dependent or unreadable records exist")
    if approval != plan["approval_sha256"]:
        raise ValueError("Approval does not match the current plan; review a new dry run")
    target = Path(plan["path"])
    shutil.rmtree(target)
    return target
