"""Freeze produced handoff files and attach them to the next stage's artifact.

Bodies are copied into a gitignored freeze directory. Artifact JSON stores ``{path, name}``
only. Those paths are already stripped from Edison/Kosmos query text via
``QUERY_CONTEXT_SKIP``.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from kestrel.execution.attachments import resolve_attachment_path
from kestrel.models import EvaluationArtifact
from kestrel.models.handoff import HandoffManifest, HandoffOutput, StageGraph, StageSpec

HANDOFF_FILENAME = "handoff.json"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def find_handoff(log_dir: Path) -> Path:
    direct = Path(log_dir) / HANDOFF_FILENAME
    if direct.is_file():
        return direct
    raise FileNotFoundError(f"no {HANDOFF_FILENAME} in {log_dir}")


def resolve_stage_artifact(root: Path, spec: StageSpec) -> Path:
    """Resolve ``spec.artifact`` (path or glob) to exactly one file under ``root``."""
    matches = [p for p in sorted(Path(root).glob(spec.artifact)) if p.is_file()]
    if len(matches) != 1:
        raise FileNotFoundError(
            f"artifact {spec.artifact!r} under {root} matched {len(matches)} files; "
            "need exactly one"
        )
    return matches[0]


def stage_by_id(graph: StageGraph, stage_id: str) -> StageSpec:
    for stage in graph.stages:
        if stage.stage_id == stage_id:
            return stage
    raise KeyError(f"unknown stage_id {stage_id!r}")


def next_stage(graph: StageGraph, stage_id: str) -> StageSpec | None:
    ids = [s.stage_id for s in graph.stages]
    try:
        i = ids.index(stage_id)
    except ValueError as exc:
        raise KeyError(f"unknown stage_id {stage_id!r}") from exc
    if i + 1 >= len(graph.stages):
        return None
    return graph.stages[i + 1]


def resolve_produced_file(log_dir: Path, name: str) -> Path:
    """Find a produced file by declared name under the complete-log directory."""
    direct = Path(log_dir) / name
    if direct.is_file():
        return direct
    matches = [p for p in Path(log_dir).rglob(name) if p.is_file() and p.name == Path(name).name]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise FileNotFoundError(f"produced file {name!r} not found under {log_dir}")
    raise FileNotFoundError(f"produced file {name!r} is ambiguous under {log_dir}: {matches}")


def freeze_stage(
    log_dir: Path,
    graph: StageGraph,
    stage_id: str,
    freeze_dir: Path,
    *,
    manifest: HandoffManifest | None = None,
) -> HandoffManifest:
    """Verify produced files, copy them into ``freeze_dir / stage_id``, record checksums.

    Does not git-add. The freeze directory is intended to live under gitignored ``data/``.
    """
    stage = stage_by_id(graph, stage_id)
    log_dir = Path(log_dir)
    if manifest is None:
        manifest = HandoffManifest.model_validate_json(find_handoff(log_dir).read_text())
    if manifest.stage_id != stage_id:
        raise ValueError(
            f"handoff stage_id {manifest.stage_id!r} does not match requested {stage_id!r}"
        )
    dest = Path(freeze_dir) / stage_id
    dest.mkdir(parents=True, exist_ok=True)
    by_name = {item.name: item for item in manifest.outputs}
    missing_decl = [name for name in stage.produces if name not in by_name]
    if missing_decl:
        raise ValueError(f"handoff for {stage_id!r} is missing declared produces {missing_decl}")
    extra_decl = [name for name in by_name if name not in set(stage.produces)]
    if extra_decl:
        raise ValueError(
            f"handoff for {stage_id!r} declares extra outputs {extra_decl} not in produces"
        )
    frozen: list[HandoffOutput] = []
    for name in stage.produces:
        src = resolve_produced_file(log_dir, name)
        digest = sha256_file(src)
        declared = by_name[name].sha256
        if declared is not None and declared != digest:
            raise ValueError(f"{name}: handoff sha256 {declared} does not match file {digest}")
        target = dest / Path(name).name
        shutil.copy2(src, target)
        frozen.append(HandoffOutput(name=name, sha256=digest, path=str(target.relative_to(dest))))
    updated = manifest.model_copy(update={"outputs": frozen})
    (dest / HANDOFF_FILENAME).write_text(updated.model_dump_json(indent=2) + "\n")
    return updated


def _attachment_entry(path: Path, name: str) -> dict[str, str]:
    return {"path": str(path.resolve()), "name": name, "review_role": "handoff_context"}


def attach_frozen_outputs(
    artifact: EvaluationArtifact,
    outputs: Sequence[HandoffOutput],
    freeze_stage_dir: Path,
) -> EvaluationArtifact:
    """Attach frozen files to each task and mark them as handoff context for review."""
    freeze_stage_dir = Path(freeze_stage_dir)
    entries = []
    for item in outputs:
        loc = freeze_stage_dir / (item.path or Path(item.name).name)
        loc = resolve_attachment_path(loc, [freeze_stage_dir])
        if not loc.is_file():
            raise FileNotFoundError(f"frozen output {item.name!r} not found at {loc}")
        if item.sha256 is not None:
            got = sha256_file(loc)
            if got != item.sha256:
                raise ValueError(
                    f"{item.name}: frozen sha256 {got} does not match manifest {item.sha256}"
                )
        entries.append(_attachment_entry(loc, item.name))
    tasks = []
    for task in artifact.tasks:
        ctx: dict[str, Any] = dict(task.context)
        existing = ctx.get("attachments")
        merged: list[Any] = list(existing) if isinstance(existing, list) else []
        by_name = {
            str(row.get("name") or Path(str(row.get("path", ""))).name): i
            for i, row in enumerate(merged)
            if isinstance(row, dict)
        }
        for entry in entries:
            idx = by_name.get(entry["name"])
            if idx is None:
                merged.append(entry)
            else:
                merged[idx] = entry
        ctx["attachments"] = merged
        tasks.append(task.model_copy(update={"context": ctx}))
    return artifact.model_copy(update={"tasks": tasks})


def promote_stage(
    log_dir: Path,
    graph: StageGraph,
    stage_id: str,
    freeze_dir: Path,
    next_artifact: EvaluationArtifact | None = None,
    *,
    manifest: HandoffManifest | None = None,
) -> tuple[HandoffManifest, EvaluationArtifact | None]:
    """Freeze ``stage_id`` outputs and, if a next artifact is given, attach them to it."""
    frozen = freeze_stage(log_dir, graph, stage_id, freeze_dir, manifest=manifest)
    nxt = next_stage(graph, stage_id)
    if next_artifact is None:
        return frozen, None
    if nxt is None:
        raise ValueError(f"stage {stage_id!r} is last; nothing to promote into")
    expected = set(nxt.consumes)
    got = {item.name for item in frozen.outputs}
    if expected != got:
        raise ValueError(
            f"frozen outputs {sorted(got)} do not match next stage consumes {sorted(expected)}"
        )
    promoted = attach_frozen_outputs(next_artifact, frozen.outputs, Path(freeze_dir) / stage_id)
    return frozen, promoted


def write_artifact_json(artifact: EvaluationArtifact, path: Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(artifact.model_dump(mode="json"), indent=2) + "\n")
