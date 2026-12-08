"""Materialize named files from a Kosmos complete log for ``freeze_stage``.

Kosmos stores project-entry bodies under ``files/project_entries``.
``freeze_stage`` copies plain filenames and reads ``handoff.json``
(``kestrel.handoff/v1``). This module unwraps caller-supplied names and writes
that checksum manifest from a JSON source file. It does not copy list-valued
fields into ``handoff.json``. It does not parse Heron queries.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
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


@dataclass(frozen=True)
class HandoffSpec:
    """Required output files for an unattended stage run."""

    source_name: str
    names: tuple[str, ...]
    stage_id: str | None = None

    def __post_init__(self) -> None:
        if self.source_name not in self.names or len(set(self.names)) != len(self.names):
            raise ValueError("Require unique freeze_files including handoff_file")
        if any(not name or name in {".", ".."} or Path(name).name != name for name in self.names):
            raise ValueError("Handoff names must be plain filenames")

    def kwargs(self, session_id: str | None) -> dict[str, Any]:
        return dict(
            names=self.names,
            source_name=self.source_name,
            expected_stage_id=self.stage_id,
            expected_session_id=session_id,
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


def named_record_paths(log_dir: Path, names: Sequence[str]) -> list[Path]:
    """Direct paths (including absent ones) and the project entry index candidates."""
    direct = [p for name in names for p in (log_dir / name, log_dir / "files" / name)]
    return direct + sorted((log_dir / "files" / "project_entries").glob("*.json"))


def named_bytes(log_dir: Path, name: str) -> Iterator[bytes]:
    direct, mirror, *entries = named_record_paths(log_dir, [name])
    for path in (direct, mirror):
        if path.is_file():
            yield path.read_bytes()
    for path in entries:
        try:
            payload = json.loads(path.read_bytes())
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if _entry_name(payload) != name:
            continue
        if text := _entry_text(payload):
            yield text.encode("utf-8")
            continue
        sidecar = path.with_suffix(".content")
        if sidecar.is_file():
            try:
                data = sidecar.read_bytes()
            except OSError:
                continue
            if data:
                yield data


def undownloaded_named_entries(log_dir: Path, names: Sequence[str] | set[str]) -> list[str]:
    """Return required names present in project_entries metadata with no readable body."""
    log_dir = Path(log_dir)
    entries_dir = log_dir / "files" / "project_entries"
    if not entries_dir.is_dir():
        return []
    present_in_entries: set[str] = set()
    for path in sorted(entries_dir.glob("*.json")):
        try:
            payload = json.loads(path.read_bytes())
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        entry_name = _entry_name(payload)
        if entry_name:
            present_in_entries.add(entry_name)
    undownloaded: list[str] = []
    for name in sorted(set(names)):
        if name in present_in_entries and next(named_bytes(log_dir, name), None) is None:
            undownloaded.append(name)
    return undownloaded


def _write_named(log_dir: Path, name: str) -> Path | None:
    direct = log_dir / name
    if direct.is_file():
        return direct
    for body in named_bytes(log_dir, name):
        direct.write_bytes(body)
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
    source_bytes: bytes | None = None,
    companion_bytes: Mapping[str, bytes] | None = None,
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
        if name == source_name and source_bytes is not None:
            digest = "sha256:" + hashlib.sha256(source_bytes).hexdigest()
        elif companion_bytes is not None:
            if name not in companion_bytes:
                return None
            digest = "sha256:" + hashlib.sha256(companion_bytes[name]).hexdigest()
        elif path.is_file():
            digest = sha256_file(path)
        else:
            return None
        outputs.append(HandoffOutput(name=name, sha256=digest, path=name))
    declared = {}
    for item in _refs(source.get("outputs")):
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
    for item in _refs(source.get("inputs")):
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


def _refs(value: Any) -> list:
    return value if isinstance(value, list) else []


def select_splice_handoff(
    log_dir: Path,
    *,
    names: Sequence[str],
    source_name: str,
    expected_stage_id: str | None = None,
    expected_session_id: str | None = None,
) -> tuple[str, list[str], tuple[bytes, HandoffManifest] | None]:
    """Select a unique complete source without materializing or changing any files."""
    companions = {
        name: next(named_bytes(log_dir, name), None) for name in names if name != source_name
    }
    missing = [name for name, body in companions.items() if body is None]
    companion_bytes = {name: body for name, body in companions.items() if body is not None}
    selected: tuple[bytes, HandoffManifest] | None = None
    seen = set()
    for body in named_bytes(log_dir, source_name):
        if body in seen:
            continue
        seen.add(body)
        if missing:
            break
        try:
            source = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(source, dict) or source.get("pending") != []:
            continue
        stage_id = source.get("stage_id") or source.get("splice_id")
        if expected_stage_id is not None and stage_id != expected_stage_id:
            continue
        session_id = source.get("session_id")
        if expected_session_id is not None and session_id not in (None, expected_session_id):
            continue
        manifest = kestrel_handoff_from_manifest(
            log_dir,
            source,
            names,
            source_name=source_name,
            source_bytes=body,
            companion_bytes=companion_bytes,
        )
        if manifest is not None:
            if selected is not None:
                return "ambiguous", [], None
            selected = body, manifest
    if not seen:
        missing.append(source_name)
    status = "available" if selected else "missing" if not seen else "incomplete"
    return status, missing, selected


def prepare_log_for_promote(
    log_dir: Path,
    *,
    names: Sequence[str],
    source_name: str,
    expected_stage_id: str | None = None,
    expected_session_id: str | None = None,
) -> dict[str, Any]:
    """Write ``handoff.json`` only for a unique, complete source with matching output hashes."""
    log_dir = Path(log_dir)
    dest = log_dir / HANDOFF_FILENAME
    dest.unlink(missing_ok=True)
    status, missing, selected = select_splice_handoff(
        log_dir,
        names=names,
        source_name=source_name,
        expected_stage_id=expected_stage_id,
        expected_session_id=expected_session_id,
    )
    if selected is None:
        return {"complete": False, "missing": missing, "handoff": None, "status": status}
    body, manifest = selected
    materialize_named_files(log_dir, [name for name in names if name != source_name])
    (log_dir / source_name).write_bytes(body)
    dest.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return {"complete": True, "missing": [], "handoff": str(dest), "status": status}
