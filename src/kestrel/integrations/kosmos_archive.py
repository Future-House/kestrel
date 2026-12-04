"""Local catalog of live and post-hoc Kosmos session records."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Literal
from uuid import uuid4

from kestrel.models.results import AgentRunResult

SCHEMA = "kestrel.kosmos_run/v1"
_COMPONENT = re.compile(r"[a-zA-Z0-9_-]{1,128}")


def new_run_dir(
    root: Path, *, session_id: str, project_id: str | None, persona_id: str | None
) -> Path:
    def segment(value: str | None) -> str:
        if value is None:
            return "unknown"
        if not isinstance(value, str) or not _COMPONENT.fullmatch(value):
            raise ValueError("Invalid Kosmos directory identifier")
        return value

    path = root.resolve().joinpath(
        "kosmos", segment(persona_id), segment(project_id), segment(session_id), uuid4().hex
    )
    if path.resolve() != path:
        raise ValueError("Kosmos catalog path must not traverse symlinks")
    return path


def _published_result(result: AgentRunResult, source: Path, target: Path) -> AgentRunResult:
    def rebase(metadata: dict, keys: tuple[str, ...]) -> dict:
        updated = dict(metadata)
        for key in keys:
            value = metadata.get(key)
            if isinstance(value, str) and value:
                path = Path(value).resolve()
                if path.is_relative_to(source):
                    updated[key] = str(target / path.relative_to(source))
        return updated

    saved = result.model_copy(deep=True)
    for row in saved.results:
        if row.response is not None:
            row.response.metadata = rebase(
                row.response.metadata, ("kosmos_log_dir", "handoff_path")
            )
    if saved.usage is not None:
        saved.usage.extra = rebase(saved.usage.extra, ("kosmos_log_dir",))
    return saved


def publish_run(
    root: Path,
    source: Path,
    *,
    mode: Literal["live", "posthoc", "unknown"],
    result: AgentRunResult | None = None,
    batch_result: str | None = None,
    move: bool = False,
) -> Path:
    """Publish a completed capture; move only when source is a managed directory."""
    from shutil import copytree

    root = root.resolve()
    source = source.resolve(strict=True)
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    session = manifest.get("session_id")
    if not session:
        raise ValueError("Kosmos manifest has no session ID")
    ids = {key: manifest.get(key) for key in ("session_id", "project_id", "persona_id")}
    dest = new_run_dir(root, **ids)
    in_place = source.name == "provider" and source.parent.parent == dest.parent
    if in_place:
        dest = source.parent
    dest.mkdir(parents=True, exist_ok=in_place)
    target = dest / "provider"
    record = {
        "schema_version": SCHEMA,
        "run_id": f"kosmos:{dest.name}",
        **ids,
        "collection_mode": mode,
        "batch_result": batch_result,
        "evaluation": "evaluation.json" if result is not None else None,
    }
    temp = dest / ".run.json.tmp"
    try:
        if result is not None:
            (dest / "evaluation.json").write_text(
                _published_result(result, source, target).model_dump_json(indent=2),
                encoding="utf-8",
            )
        temp.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        if not in_place:
            if move:
                source.rename(target)
            else:
                copytree(source, target, symlinks=True)
        temp.replace(dest / "run.json")
    except Exception:
        if move and not in_place and target.exists() and not source.exists():
            target.rename(source)
        raise
    return target


def migrate_legacy(root: Path, legacy_root: Path, *, apply: bool = False) -> list[dict]:
    """Inventory and relocate complete logs without changing the provider payloads."""
    from kestrel.models.batch import BatchRun

    root = root.resolve()
    legacy_root = legacy_root.resolve()
    sources = set(legacy_root.rglob("manifest.json"))
    sources.update(root.glob("batches/*/harvests/**/manifest.json"))
    linked: dict[Path, list[tuple[str, AgentRunResult]]] = {}
    legacy_indexes = sorted(legacy_root.glob("batches/*/batch.json"))
    indexes = [(index, index) for index in sorted(root.glob("batches/*/batch.json"))]
    indexes.extend((index, root / index.relative_to(legacy_root)) for index in legacy_indexes)
    batches = {}
    for index, target_index in indexes:
        if index.resolve() != index or (index != target_index and target_index.parent.exists()):
            raise ValueError(f"Unsafe or conflicting batch destination: {target_index}")
        batch = BatchRun.model_validate_json(index.read_bytes())
        batches[index] = (target_index, batch)
        for item in batch.items:
            if not item.complete_log or not item.result_path:
                continue
            path = index.parent / Path(item.result_path).name
            if path.resolve() != path or not path.is_file():
                continue
            result = AgentRunResult.model_validate_json(path.read_bytes())
            if (result.artifact_id, result.status.value) == (item.artifact_id, item.status):
                linked.setdefault(Path(item.complete_log).resolve(), []).append(
                    ((target_index.parent / path.name).relative_to(root).as_posix(), result)
                )
    report = []
    moved: dict[Path, Path] = {}
    for path in sorted(sources):
        source = path.parent
        try:
            if path.resolve() != path:
                raise ValueError("Symlinked source")
            manifest = json.loads(path.read_text(encoding="utf-8"))
            session = manifest.get("session_id")
            if not session:
                raise ValueError("Missing session ID")
            group = new_run_dir(
                root,
                session_id=session,
                project_id=manifest.get("project_id"),
                persona_id=manifest.get("persona_id"),
            ).parent
            candidates = linked.get(source, [])
            if len(candidates) > 1:
                raise ValueError("Multiple batch evaluations reference this capture")
            batch_path, result = candidates[0] if candidates else (None, None)
            mode = (
                "posthoc"
                if (source / "monitor.json").is_file()
                else ("live" if result is not None or manifest.get("send") else "unknown")
            )
            row = {"source": str(source), "group": str(group), "collection_mode": mode}
            if apply:
                target = publish_run(
                    root, source, mode=mode, result=result, batch_result=batch_path, move=True
                )
                row["destination"] = str(target)
                moved[source] = target
                boundary = legacy_root if source.is_relative_to(legacy_root) else root / "batches"
                parent = source.parent
                while parent != boundary:
                    try:
                        parent.rmdir()
                    except OSError:
                        break
                    parent = parent.parent
            report.append(row)
        except (OSError, ValueError) as exc:
            report.append({"source": str(source), "error": str(exc)})
    if apply:
        for index, (target_index, batch) in batches.items():
            if index != target_index:
                target_index.parent.parent.mkdir(parents=True, exist_ok=True)
                index.parent.rename(target_index.parent)
            dirty = index != target_index
            for item in batch.items:
                target = moved.get(Path(item.complete_log).resolve()) if item.complete_log else None
                if target is not None:
                    item.complete_log = str(target)
                    dirty = True
                if index != target_index and item.result_path:
                    item.result_path = str(target_index.parent / Path(item.result_path).name)
            if dirty:
                temp = target_index.with_suffix(".tmp")
                temp.write_text(batch.model_dump_json(indent=2), encoding="utf-8")
                temp.replace(target_index)
    return report
