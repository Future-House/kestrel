"""Local task pools: candidate items that evaluation designers can select from.

A pool is a YAML/JSON file with a header (id, version, license, provenance) and items.
Its revision is the SHA-256 of the file bytes, so selections are pinned to exact content.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml
from pydantic import Field, JsonValue

from kestrel.models import (
    ConstructKind,
    DataProvenance,
    DataSource,
    EvalTask,
    GraderSpec,
    SourceRef,
    Split,
)
from kestrel.models.common import StrictModel


class PoolItem(StrictModel):
    item_id: str
    family: str
    construct_kind: ConstructKind
    tags: list[str] = Field(default_factory=list)
    prompt: str
    context: dict[str, JsonValue] = Field(default_factory=dict)
    options: list[str] | None = None
    reference: JsonValue = None
    grader: GraderSpec
    required_tools: list[str] = Field(default_factory=list)
    split: Split = Split.DEV
    license: str | None = Field(default=None, description="Overrides the pool license if set.")
    notes: str = ""


class TaskPool(StrictModel):
    pool_id: str
    version: str
    description: str = ""
    license: str | None = None
    provenance: DataProvenance
    items: list[PoolItem]
    # Filled at load time, not authored.
    path: str | None = None
    revision: str | None = None

    def to_source(self) -> DataSource:
        return DataSource(
            source_id=f"pool:{self.pool_id}",
            kind="pool",
            uri=self.path or f"pool:{self.pool_id}",
            revision=self.revision,
            license=self.license,
            provenance=self.provenance,
        )

    def item_to_task(self, item: PoolItem, construct_ids: list[str] | None = None) -> EvalTask:
        return EvalTask(
            construct_ids=construct_ids or [],
            family=item.family,
            construct_kind=item.construct_kind,
            prompt=item.prompt,
            context=item.context,
            options=item.options,
            reference=item.reference,
            grader=item.grader,
            required_tools=item.required_tools,
            source=SourceRef(source_id=f"pool:{self.pool_id}", original_item_id=item.item_id),
            split=item.split,
            tags=item.tags,
        )


def _read_structured(path: Path) -> object:
    text = path.read_text(encoding="utf-8")
    if path.suffix in {".yaml", ".yml"}:
        return yaml.safe_load(text)
    return json.loads(text)


def load_pool(path: str | Path) -> TaskPool:
    path = Path(path)
    raw = _read_structured(path)
    if not isinstance(raw, dict):
        raise ValueError(f"Pool file {path} must contain a mapping")
    pool = TaskPool.model_validate(raw)
    ids = [i.item_id for i in pool.items]
    if len(ids) != len(set(ids)):
        raise ValueError(f"Pool {pool.pool_id} has duplicate item_ids")
    pool.path = str(path)
    pool.revision = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    return pool
