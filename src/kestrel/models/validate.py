"""Artifact validation: JSON schema (via pydantic) plus referential integrity."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError

from kestrel.models.artifact import EvaluationArtifact


def semantic_errors(art: EvaluationArtifact) -> list[str]:
    errs = []
    ids = [t.task_id for t in art.tasks]
    if len(ids) != len(set(ids)):
        errs.append("duplicate task_id values")
    constructs = {c.id for c in art.constructs}
    sources = {s.source_id for s in art.sources}
    for t in art.tasks:
        if constructs and (missing := set(t.construct_ids) - constructs):
            errs.append(f"{t.task_id}: undeclared constructs {sorted(missing)}")
        if t.source and sources and t.source.source_id not in sources:
            errs.append(f"{t.task_id}: undeclared source {t.source.source_id}")
        if t.options is not None and len(t.options) < 2:
            errs.append(f"{t.task_id}: fewer than two options")
    return errs


def validate_artifact_json(text: str) -> tuple[EvaluationArtifact | None, list[str]]:
    try:
        art = EvaluationArtifact.model_validate_json(text)
    except ValidationError as exc:
        return None, [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]
    return art, semantic_errors(art)


def validate_artifact_file(path: str | Path) -> tuple[EvaluationArtifact | None, list[str]]:
    return validate_artifact_json(Path(path).read_text(encoding="utf-8"))


def artifact_json_schema() -> str:
    return json.dumps(EvaluationArtifact.model_json_schema(), indent=2)
