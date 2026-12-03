"""Safe local file and multi-file case bundle loading, hashing, and variant materialization."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import Any

from kestrel.recipes.models import RowFormat
from kestrel.recipes.steps import RecipeError, Row, read_rows

DEFAULT_INLINE_TEXT_MAX_BYTES = 256 * 1024


def sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def validate_relpath(rel: str, *, label: str = "relative path") -> Path:
    """Validate a clean relative POSIX-style path without absolute prefix or '..'."""
    if not rel or rel.startswith("/") or "\\" in rel:
        raise RecipeError(f"invalid {label} {rel!r}: must be a clean relative POSIX path")
    p = Path(rel)
    if p.is_absolute() or any(part in {"", ".", ".."} for part in p.parts):
        raise RecipeError(f"invalid {label} {rel!r}: path traversal is forbidden")
    return p


def resolve_local_path(root: Path, rel: str, *, label: str = "local path") -> Path:
    """Resolve ``rel`` under ``root`` while rejecting symlinks and root escapes."""
    rel_path = validate_relpath(rel, label=label)
    base = root.resolve()
    cur = base
    for part in rel_path.parts:
        cur = cur / part
        if cur.is_symlink():
            raise RecipeError(f"unsafe {label} {rel!r}: symlinks are forbidden")
    resolved = cur.resolve()
    if not resolved.is_relative_to(base):
        raise RecipeError(f"unsafe {label} {rel!r}: escapes local root {base}")
    return resolved


def resolve_source_root(local_root: Path | None, source_path: str | None) -> Path:
    """Resolve the base directory for a local source."""
    base = (local_root or Path.cwd()).resolve()
    if not source_path:
        return base
    return resolve_local_path(base, source_path, label="source path")


def _try_decode_text(data: bytes, max_bytes: int) -> str | None:
    if len(data) > max_bytes:
        return None
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def file_entry_from_bytes(
    relpath: str,
    data: bytes,
    *,
    max_inline_text_bytes: int = DEFAULT_INLINE_TEXT_MAX_BYTES,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "relpath": relpath,
        "sha256": sha256_bytes(data),
        "bytes": len(data),
    }
    text = _try_decode_text(data, max_inline_text_bytes)
    if text is not None:
        entry["text"] = text
    return entry


def bundle_digest(files: dict[str, dict[str, Any]]) -> str:
    """Deterministic SHA-256 over a bundle's sorted file relpaths, digests, and byte sizes."""
    from kestrel.models.common import canonical_json

    summary = [
        {"relpath": k, "sha256": files[k]["sha256"], "bytes": files[k]["bytes"]}
        for k in sorted(files)
    ]
    return sha256_bytes(canonical_json(summary).encode("utf-8"))


def list_bundle_cases(bundle_root: Path, explicit_cases: list[str] | None = None) -> list[str]:
    """Return sorted case directory names under ``bundle_root``."""
    if not bundle_root.is_dir():
        raise RecipeError(f"bundle root directory not found: {bundle_root}")
    if explicit_cases:
        cases: list[str] = []
        seen: set[str] = set()
        for name in explicit_cases:
            rel = validate_relpath(name, label="case directory")
            if len(rel.parts) != 1:
                raise RecipeError(f"case directory must be a direct child name, got {name!r}")
            if name in seen:
                raise RecipeError(f"duplicate case directory {name!r}")
            seen.add(name)
            cdir = resolve_local_path(bundle_root, name, label="case directory")
            if not cdir.is_dir():
                raise RecipeError(f"case directory not found: {cdir}")
            cases.append(name)
        return cases

    found: list[str] = []
    for child in sorted(bundle_root.iterdir(), key=lambda p: p.name):
        if child.name.startswith("."):
            continue
        if child.is_symlink():
            raise RecipeError(f"unsafe bundle entry {child.name!r}: symlinks are forbidden")
        if child.is_dir():
            found.append(child.name)
    if not found:
        raise RecipeError(f"no case subdirectories found in bundle root {bundle_root}")
    return found


def _walk_bundle_files(case_dir: Path) -> list[tuple[str, Path]]:
    """Deterministically enumerate regular files under ``case_dir``; refuse symlinks."""
    entries: list[tuple[str, Path]] = []

    def _visit(cur: Path) -> None:
        for child in sorted(cur.iterdir(), key=lambda p: p.name):
            if child.is_symlink():
                raise RecipeError(
                    f"unsafe symlink inside bundle {case_dir.name}: {child.relative_to(case_dir)}"
                )
            if child.is_dir():
                _visit(child)
            elif child.is_file():
                rel = child.relative_to(case_dir).as_posix()
                entries.append((rel, child))

    _visit(case_dir)
    return entries


def read_bundle_source(
    bundle_root: Path,
    *,
    explicit_cases: list[str] | None = None,
    max_inline_text_bytes: int = DEFAULT_INLINE_TEXT_MAX_BYTES,
) -> tuple[list[Row], dict[str, str], list[str]]:
    """Read multi-file case bundles into canonical rows and ``<case_id>/<relpath>`` hashes."""
    cases = list_bundle_cases(bundle_root, explicit_cases)
    rows: list[Row] = []
    file_hashes: dict[str, str] = {}
    for case_id in cases:
        case_dir = resolve_local_path(bundle_root, case_id, label="case directory")
        files: dict[str, dict[str, Any]] = {}
        for rel, fpath in _walk_bundle_files(case_dir):
            data = fpath.read_bytes()
            entry = file_entry_from_bytes(
                rel, data, max_inline_text_bytes=max_inline_text_bytes
            )
            files[rel] = entry
            file_hashes[f"{case_id}/{rel}"] = entry["sha256"]
        if not files:
            raise RecipeError(f"case bundle {case_id!r} contains no files")
        rows.append(
            {
                "case_id": case_id,
                "bundle_relpath": case_id,
                "bundle_sha256": bundle_digest(files),
                "files": files,
            }
        )
    return rows, file_hashes, cases


def read_local_flat_source(
    base_root: Path,
    *,
    source_path: str | None,
    files: list[str],
    fmt: RowFormat,
) -> tuple[list[Row], dict[str, str]]:
    """Read pinned local JSONL/JSON/CSV/Parquet files and return rows + per-file SHA-256."""
    root = resolve_source_root(base_root, source_path) if source_path and files else base_root
    targets = list(files) if files else ([source_path] if source_path else [])
    if not targets:
        raise RecipeError("local flat source requires path or files")
    all_rows: list[Row] = []
    hashes: dict[str, str] = {}
    for rel in targets:
        p = resolve_local_path(root, rel, label="local source file")
        if not p.is_file():
            raise RecipeError(f"local source file not found: {p}")
        hashes[rel] = sha256_file(p)
        all_rows.extend(read_rows(p, fmt))
    return all_rows, hashes


def materialize_variant_bundle(
    *,
    base_bundle_dir: Path | None,
    base_files: dict[str, dict[str, Any]],
    file_edits: dict[str, str | bytes | None],
    dest_dir: Path | None = None,
    max_inline_text_bytes: int = DEFAULT_INLINE_TEXT_MAX_BYTES,
) -> dict[str, dict[str, Any]]:
    """Apply ``file_edits`` without mutating ``base_bundle_dir``.

    When ``dest_dir`` is provided, writes the full derived bundle to ``dest_dir``.
    Returns the new ``files`` metadata mapping (sorted keys, updated SHA-256/bytes/text).
    """
    validated_edits: dict[str, bytes | None] = {}
    for raw_rel, content in file_edits.items():
        rel_path = validate_relpath(raw_rel, label="file_edits path")
        norm = rel_path.as_posix()
        if content is None:
            validated_edits[norm] = None
        elif isinstance(content, str):
            validated_edits[norm] = content.encode("utf-8")
        elif isinstance(content, bytes):
            validated_edits[norm] = content
        else:
            raise RecipeError(
                f"file_edits[{raw_rel!r}] must be str, bytes, or None, got {type(content).__name__}"
            )

    if dest_dir is not None:
        if dest_dir.exists():
            shutil.rmtree(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)

    new_files: dict[str, dict[str, Any]] = {}
    all_keys = sorted(set(base_files) | set(validated_edits))
    for rel in all_keys:
        if rel in validated_edits:
            edited = validated_edits[rel]
            if edited is None:
                continue  # file deleted in derived variant
            data = edited
        else:
            if base_bundle_dir is not None:
                src_path = resolve_local_path(base_bundle_dir, rel, label="base bundle file")
                data = src_path.read_bytes()
            elif isinstance(base_files[rel].get("text"), str):
                data = base_files[rel]["text"].encode("utf-8")
            else:
                raise RecipeError(
                    f"cannot materialize base bundle file {rel!r} without base_bundle_dir or text"
                )
        if dest_dir is not None:
            out_path = resolve_local_path(dest_dir, rel, label="derived bundle file")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(data)
        new_files[rel] = file_entry_from_bytes(
            rel, data, max_inline_text_bytes=max_inline_text_bytes
        )
    return new_files
