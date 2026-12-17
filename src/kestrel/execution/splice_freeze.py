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
import shutil
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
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


def iter_named_sources(log_dir: Path, name: str) -> Iterator[Path | bytes]:
    """Yield readable sources for ``name`` without loading non-inlined files into memory.

    Direct files, ``files/<name>`` mirrors, and ``.content`` sidecars are yielded as
    ``Path`` objects for streaming SHA-256 verification and copy-based materialization;
    inline JSON ``content`` strings are yielded as UTF-8 ``bytes``.
    """
    direct, mirror, *entries = named_record_paths(log_dir, [name])
    for path in (direct, mirror):
        if path.is_file():
            yield path
    for _, src in _named_storage_sources(entries, name):
        if src is not None:
            yield src


def _named_storage_sources(
    entries: Sequence[Path], name: str
) -> Iterator[tuple[str, Path | bytes | None]]:
    for path in entries:
        try:
            payload = json.loads(path.read_bytes())
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if _entry_name(payload) != name:
            continue
        if text := _entry_text(payload):
            yield path.stem, text.encode("utf-8")
            continue
        sidecar = path.with_suffix(".content")
        try:
            src = sidecar if sidecar.stat().st_size > 0 else None
        except OSError:
            src = None
        yield path.stem, src


def named_storage_bodies(log_dir: Path, name: str) -> Iterator[tuple[str, bytes | None]]:
    """Yield harvested storage entry IDs and bodies, without filename mirrors."""
    _, _, *entries = named_record_paths(log_dir, [name])
    for entry_id, src in _named_storage_sources(entries, name):
        yield entry_id, src.read_bytes() if isinstance(src, Path) else src


def _source_sha256(src: Path | bytes) -> str:
    if isinstance(src, Path):
        return sha256_file(src)
    return "sha256:" + hashlib.sha256(src).hexdigest()


def _materialize_source(src: Path | bytes, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(src, Path):
        if dest.is_file() and src.resolve() == dest.resolve():
            return dest
        with NamedTemporaryFile(mode="wb", dir=dest.parent, delete=False) as temp:
            staged = Path(temp.name)
        try:
            shutil.copyfile(src, staged)
            staged.replace(dest)
        finally:
            staged.unlink(missing_ok=True)
        return dest
    with NamedTemporaryFile(mode="wb", dir=dest.parent, delete=False) as temp:
        staged = Path(temp.name)
        try:
            temp.write(src)
            temp.close()
            staged.replace(dest)
        finally:
            staged.unlink(missing_ok=True)
    return dest


def named_bytes(log_dir: Path, name: str) -> Iterator[bytes]:
    for src in iter_named_sources(log_dir, name):
        if isinstance(src, Path):
            try:
                data = src.read_bytes()
            except OSError:
                continue
            if data:
                yield data
        elif src:
            yield src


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
        if name in present_in_entries and next(iter_named_sources(log_dir, name), None) is None:
            undownloaded.append(name)
    return undownloaded


def _write_named(log_dir: Path, name: str) -> Path | None:
    direct = log_dir / name
    if direct.is_file():
        return direct
    for src in iter_named_sources(log_dir, name):
        return _materialize_source(src, direct)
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
    companion_digests: Mapping[str, str] | None = None,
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
        elif companion_digests is not None:
            if name not in companion_digests:
                return None
            raw_digest = companion_digests[name]
            digest = (
                raw_digest
                if raw_digest.startswith("sha256:")
                else "sha256:" + _bare_sha(raw_digest)
            )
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
    log_dir = Path(log_dir)
    companion_sources: dict[str, list[Path | bytes]] = {
        name: list(iter_named_sources(log_dir, name)) for name in names if name != source_name
    }
    missing = [name for name, srcs in companion_sources.items() if not srcs]
    digest_cache: dict[tuple[str, int], str] = {}

    def _cached_digest(name: str, idx: int, src: Path | bytes) -> str:
        key = (name, idx)
        cached = digest_cache.get(key)
        if cached is None:
            cached = _source_sha256(src)
            digest_cache[key] = cached
        return cached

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
        declared: dict[str, str] = {}
        for item in _refs(source.get("outputs")):
            if (
                isinstance(item, dict)
                and isinstance(item.get("name"), str)
                and isinstance(item.get("sha256"), str)
            ):
                declared[item["name"]] = _bare_sha(item["sha256"])
        matched_digests: dict[str, str] = {}
        all_matched = True
        for comp_name, srcs in companion_sources.items():
            expected_sha = declared.get(comp_name)
            if not expected_sha:
                all_matched = False
                break
            found_digest: str | None = None
            for idx, src in enumerate(srcs):
                try:
                    cand_digest = _cached_digest(comp_name, idx, src)
                except OSError:
                    continue
                if _bare_sha(cand_digest) == expected_sha:
                    found_digest = cand_digest
                    break
            if found_digest is None:
                all_matched = False
                break
            matched_digests[comp_name] = found_digest
        if not all_matched:
            continue
        manifest = kestrel_handoff_from_manifest(
            log_dir,
            source,
            names,
            source_name=source_name,
            source_bytes=body,
            companion_digests=matched_digests,
        )
        if manifest is not None:
            if selected is not None:
                return "ambiguous", [], None
            selected = body, manifest
    if not seen:
        missing.append(source_name)
    status = "available" if selected else "missing" if not seen else "incomplete"
    return status, missing, selected


def verify_stage_handoff(
    log_dir: Path,
    *,
    stage_binding: Mapping[str, Any],
    expected_session_id: str | None = None,
    expected_project_id: str | None = None,
    source_body: bytes | None = None,
) -> tuple[str, tuple[bytes, HandoffManifest] | None]:
    """Verify a stage's completed handoff manifest and companions against ``stage_binding``.

    Excludes any candidate handoff whose SHA-256 matches ``stage_binding['input_checksums']``,
    matches ``stage_binding['stage_id']`` against ``stage_id``/``splice_id``, requires
    ``pending == []`` (``n_pending == 0``), and verifies every declared/required companion
    file's SHA-256 across all harvested project entries. When ``source_body`` pins a
    specific revision, its session and project IDs must match the supplied IDs exactly.
    """
    source_name = stage_binding.get("handoff_source_name")
    if (
        not isinstance(source_name, str)
        or not source_name.strip()
        or source_name in {".", ".."}
        or Path(source_name).name != source_name
    ):
        return "unconfigured", None

    raw_stage_id = stage_binding.get("stage_id")
    expected_stage_id = (
        raw_stage_id.strip() if isinstance(raw_stage_id, str) and raw_stage_id.strip() else None
    )

    raw_inputs = stage_binding.get("input_checksums")
    excluded_input_shas: dict[str, str] = {}
    if isinstance(raw_inputs, Mapping):
        for k, v in raw_inputs.items():
            if isinstance(k, str) and isinstance(v, str) and v.strip():
                excluded_input_shas[k] = _bare_sha(v)

    raw_required = (
        stage_binding.get("required_outputs")
        or stage_binding.get("handoff_files")
        or ()
    )
    required_outputs: tuple[str, ...] = tuple(
        name
        for name in raw_required
        if isinstance(name, str)
        and name
        and name != source_name
        and name not in {".", ".."}
        and Path(name).name == name
    )

    log_dir = Path(log_dir)
    selected: tuple[bytes, HandoffManifest] | None = None
    seen: set[bytes] = set()
    excluded_source_sha = excluded_input_shas.get(source_name)

    bodies = named_bytes(log_dir, source_name) if source_body is None else (source_body,)
    for body in bodies:
        if body in seen:
            continue
        seen.add(body)
        if excluded_source_sha and hashlib.sha256(body).hexdigest() == excluded_source_sha:
            continue
        try:
            source = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(source, dict):
            continue
        if source.get("pending") != []:
            continue
        if "n_pending" in source and source.get("n_pending") != 0:
            continue
        cand_stage = source.get("stage_id") or source.get("splice_id")
        if expected_stage_id is not None and cand_stage != expected_stage_id:
            continue
        if any(
            expected is not None and source.get(field) != expected
            and (source_body is not None or source.get(field) is not None)
            for field, expected in (
                ("session_id", expected_session_id), ("project_id", expected_project_id),
            )
        ):
            continue
        raw_outputs = source.get("outputs")
        if not isinstance(raw_outputs, list):
            continue
        declared: dict[str, str] = {}
        for item in raw_outputs:
            if (
                isinstance(item, dict)
                and isinstance(item.get("name"), str)
                and isinstance(item.get("sha256"), str)
                and item["name"].strip()
                and item["sha256"].strip()
            ):
                declared[item["name"]] = _bare_sha(item["sha256"])
        if required_outputs and not (set(required_outputs) <= set(declared)):
            continue
        companion_names = tuple(sorted((set(declared) | set(required_outputs)) - {source_name}))
        matched_digests: dict[str, str] = {}
        all_matched = True
        for comp_name in companion_names:
            expected_sha = declared.get(comp_name)
            if (
                not expected_sha or comp_name in {".", ".."}
                or Path(comp_name).name != comp_name
            ):
                all_matched = False
                break
            found_digest: str | None = None
            for src in iter_named_sources(log_dir, comp_name):
                try:
                    cand_digest = _source_sha256(src)
                except OSError:
                    continue
                if _bare_sha(cand_digest) == expected_sha:
                    found_digest = cand_digest
                    break
            if found_digest is None:
                all_matched = False
                break
            matched_digests[comp_name] = found_digest
        if not all_matched:
            continue
        manifest = kestrel_handoff_from_manifest(
            log_dir,
            source,
            (source_name, *companion_names),
            source_name=source_name,
            source_bytes=body,
            companion_digests=matched_digests,
        )
        if manifest is not None and manifest.n_pending == 0:
            if selected is not None:
                return "ambiguous", None
            selected = (body, manifest)

    if selected is not None:
        return "available", selected
    return ("missing" if not seen else "incomplete"), None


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
    for item in manifest.outputs:
        if item.name == source_name:
            continue
        expected_sha = _bare_sha(item.sha256 or "")
        for src in iter_named_sources(log_dir, item.name):
            try:
                cand_digest = _source_sha256(src)
            except OSError:
                continue
            if _bare_sha(cand_digest) == expected_sha:
                _materialize_source(src, log_dir / item.name)
                break
    (log_dir / source_name).write_bytes(body)
    dest.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return {"complete": True, "missing": [], "handoff": str(dest), "status": status}


def freeze_verified_stage_handoff(
    log_dir: Path,
    freeze_dir: Path,
    *,
    stage_binding: Mapping[str, Any],
    expected_session_id: str | None = None,
    expected_project_id: str | None = None,
    source_body: bytes | None = None,
) -> dict[str, Any]:
    """Materialize a verified stage handoff + companions and ``handoff.json`` into ``freeze_dir``.

    Verifies the handoff and all declared/required companions in ``log_dir`` via
    ``verify_stage_handoff``, copies the matching revision of each file via
    ``iter_named_sources`` into ``freeze_dir``, re-validates the materialized files
    with ``kestrel_handoff_from_manifest``, and writes ``handoff.json``
    (``kestrel.handoff/v1``) atomically. Leaves ``freeze_dir`` untouched when
    verification fails.
    """
    log_dir = Path(log_dir)
    freeze_path = Path(freeze_dir).resolve()
    status, selected = verify_stage_handoff(
        log_dir,
        stage_binding=stage_binding,
        expected_session_id=expected_session_id,
        expected_project_id=expected_project_id,
        source_body=source_body,
    )
    if status != "available" or selected is None:
        return {
            "frozen": False,
            "status": status,
            "freeze_dir": str(freeze_path),
            "handoff_path": None,
            "handoff_sha256": None,
            "files": [],
        }

    body, manifest = selected
    source_name = str(stage_binding["handoff_source_name"]).strip()
    source_obj = json.loads(body)
    names = [item.name for item in manifest.outputs]
    for name in names:
        if not name or name in {".", ".."} or Path(name).name != name:
            raise ValueError(f"Unsafe handoff output filename: {name!r}")

    freeze_path.mkdir(parents=True, exist_ok=True)
    for item in manifest.outputs:
        target = freeze_path / item.name
        if item.name == source_name:
            tmp = freeze_path / f".{item.name}.tmp"
            tmp.write_bytes(body)
            tmp.replace(target)
            continue
        expected_sha = _bare_sha(item.sha256 or "")
        matched_src: Path | bytes | None = None
        for src in iter_named_sources(log_dir, item.name):
            try:
                cand_digest = _source_sha256(src)
            except OSError:
                continue
            if _bare_sha(cand_digest) == expected_sha:
                matched_src = src
                break
        if matched_src is None:
            raise FileNotFoundError(
                f"Verified companion {item.name!r} ({expected_sha}) not found in {log_dir}"
            )
        tmp = freeze_path / f".{item.name}.tmp"
        _materialize_source(matched_src, tmp)
        tmp.replace(target)

    verified = kestrel_handoff_from_manifest(
        freeze_path,
        source_obj,
        names,
        source_name=source_name,
    )
    if verified is None:
        raise ValueError(
            f"Materialized handoff in {freeze_path} failed "
            "kestrel_handoff_from_manifest verification"
        )
    handoff_dest = freeze_path / HANDOFF_FILENAME
    tmp_handoff = freeze_path / f".{HANDOFF_FILENAME}.tmp"
    tmp_handoff.write_text(verified.model_dump_json(indent=2) + "\n", encoding="utf-8")
    tmp_handoff.replace(handoff_dest)
    return {
        "frozen": True,
        "status": status,
        "freeze_dir": str(freeze_path),
        "handoff_path": str(handoff_dest),
        "handoff_sha256": sha256_file(handoff_dest),
        "files": [item.name for item in verified.outputs],
    }
