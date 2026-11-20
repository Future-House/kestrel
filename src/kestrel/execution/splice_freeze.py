"""Materialize named files from a Kosmos complete log for ``freeze_stage``.

Kosmos stores project-entry bodies under ``files/project_entries``.
``freeze_stage`` copies plain filenames and reads ``handoff.json``
(``kestrel.handoff/v1``). This module unwraps caller-supplied names and writes
that checksum manifest from a JSON source file. It does not copy list-valued
fields into ``handoff.json``. It does not parse Heron queries.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from kestrel.models.handoff import HandoffManifest, HandoffOutput
from kestrel.stages.promote import HANDOFF_FILENAME, sha256_file

_SKIP_EXTRA = frozenset(
    {
        "vocabulary",
        "scope",
        "inputs",
        "outputs",
        "completed",
        "pending",
        "counts",
        "errors",
        "output_contract",
    }
)


def _entry_name(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    ds = payload.get("data_storage") if isinstance(payload.get("data_storage"), dict) else payload
    raw = ds.get("name") if isinstance(ds, dict) else None
    return str(raw or "")


def _entry_text(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    for key in ("content", "entry_data"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value
    ds = payload.get("data_storage")
    if isinstance(ds, dict):
        value = ds.get("content")
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _write_named(log_dir: Path, name: str) -> Path | None:
    direct = log_dir / name
    if direct.is_file():
        return direct
    nested = log_dir / "files" / name
    if nested.is_file():
        direct.write_bytes(nested.read_bytes())
        return direct
    entries = log_dir / "files" / "project_entries"
    if not entries.is_dir():
        return None
    for path in sorted(entries.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if _entry_name(payload) != name:
            continue
        text = _entry_text(payload)
        if not text:
            continue
        direct.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
        return direct
    return None


def _bare_sha(digest: str) -> str:
    text = digest.strip().lower()
    if text.startswith("sha256:"):
        text = text.split(":", 1)[1]
    return text


def materialize_named_files(log_dir: Path, names: Sequence[str]) -> dict[str, Any]:
    """Unwrap ``names`` to the log root. Missing names are listed; nothing is invented."""
    log_dir = Path(log_dir)
    found: list[str] = []
    missing: list[str] = []
    for name in names:
        if _write_named(log_dir, name) is None:
            missing.append(name)
        else:
            found.append(name)
    return {"found": found, "missing": missing}


def kestrel_handoff_from_manifest(
    log_dir: Path,
    source: dict[str, Any],
    names: Sequence[str],
    *,
    source_name: str,
) -> HandoffManifest | None:
    """Build ``kestrel.handoff/v1`` from a JSON object and on-disk bytes.

    Returns None when ``pending`` is non-empty or a produced file is absent.
    Checksums are computed from the files, then compared to the source object's
    ``outputs[].sha256`` (bare hex). ``source_name`` itself is not required in
    that list.
    """
    if source.get("pending") not in ([], None):
        return None
    log_dir = Path(log_dir)
    outputs: list[HandoffOutput] = []
    for name in names:
        path = log_dir / name
        if not path.is_file():
            return None
        digest = sha256_file(path)
        outputs.append(HandoffOutput(name=name, sha256=digest, path=name))
    declared = {}
    for item in source.get("outputs") or []:
        if (
            isinstance(item, dict)
            and isinstance(item.get("name"), str)
            and isinstance(item.get("sha256"), str)
        ):
            declared[item["name"]] = _bare_sha(item["sha256"])
    for item in outputs:
        if item.name == source_name:
            continue
        bare = _bare_sha(item.sha256 or "")
        if item.name not in declared or declared[item.name] != bare:
            return None
    inputs = {}
    for item in source.get("inputs") or []:
        if (
            isinstance(item, dict)
            and isinstance(item.get("name"), str)
            and isinstance(item.get("sha256"), str)
        ):
            inputs[item["name"]] = "sha256:" + _bare_sha(item["sha256"])
    extra: dict[str, str | int | float | bool | None] = {}
    for key, value in source.items():
        if key in _SKIP_EXTRA:
            continue
        if isinstance(value, str | int | float | bool) or value is None:
            extra[key] = value
    completed = source.get("completed")
    n_completed = len(completed) if isinstance(completed, list) else 0
    stage = source.get("stage_id") or source.get("splice_id") or "stage"
    run = source.get("run_id") or source.get("extraction_run_id") or "unknown"
    return HandoffManifest(
        producer=str(source.get("producer") or "kosmos"),
        stage_id=str(stage),
        run_id=str(run),
        input_checksums=inputs,
        outputs=outputs,
        n_completed=n_completed,
        n_pending=0,
        extra=extra,
    )


def prepare_log_for_promote(
    log_dir: Path,
    *,
    names: Sequence[str],
    source_name: str,
) -> dict[str, Any]:
    """Materialize ``names`` and write ``handoff.json`` when the source JSON is complete.

    ``complete`` is false when any file is missing, ``pending`` is non-empty, or a
    declared sha256 does not match the bytes. In that case ``handoff.json`` is not
    written, so ``freeze_stage`` cannot start the next stage from this log.
    """
    log_dir = Path(log_dir)
    materialized = materialize_named_files(log_dir, names)
    source_path = log_dir / source_name
    if not source_path.is_file():
        return {"complete": False, "missing": materialized["missing"], "handoff": None}
    try:
        source = json.loads(source_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"complete": False, "missing": materialized["missing"], "handoff": None}
    if not isinstance(source, dict):
        return {"complete": False, "missing": materialized["missing"], "handoff": None}
    manifest = kestrel_handoff_from_manifest(log_dir, source, names, source_name=source_name)
    if manifest is None:
        return {"complete": False, "missing": materialized["missing"], "handoff": None}
    dest = log_dir / HANDOFF_FILENAME
    dest.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return {
        "complete": not materialized["missing"],
        "missing": materialized["missing"],
        "handoff": str(dest),
    }
