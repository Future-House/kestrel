"""Stage-boundary handoff and stage-graph schemas.

Core stores producer/stage/run ids, filenames, and checksums. It does not store claim
or query text, and it does not encode a domain pipeline (DTO pass names are not columns).
Schemas: ``kestrel.handoff/v1``, ``kestrel.stage_graph/v1``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import Field, field_validator, model_validator

from kestrel.models.common import StrictModel

HANDOFF_SCHEMA_VERSION = "kestrel.handoff/v1"
STAGE_GRAPH_SCHEMA_VERSION = "kestrel.stage_graph/v1"

HandoffScalar = str | int | float | bool | None
ResourceField = Literal["cost", "elapsed_seconds"]
RESOURCE_FIELDS: tuple[ResourceField, ...] = ("cost", "elapsed_seconds")


class HandoffOutput(StrictModel):
    """One produced file. ``name`` is the declared filename, not scientific content."""

    name: str
    sha256: str | None = Field(
        default=None, description="sha256:<hex> of the file bytes. None until hashed."
    )
    path: str | None = Field(
        default=None, description="Path relative to the complete-log or freeze directory."
    )


class HandoffManifest(StrictModel):
    """Machine-readable stage boundary. No claim/query text."""

    schema_version: str = HANDOFF_SCHEMA_VERSION
    producer: str
    stage_id: str
    run_id: str
    input_checksums: dict[str, str] = Field(
        default_factory=dict,
        description="Declared input name -> sha256:<hex>. Empty if the stage consumed nothing.",
    )
    outputs: list[HandoffOutput] = Field(default_factory=list)
    n_completed: int = Field(ge=0)
    n_pending: int = Field(ge=0)
    extra: dict[str, HandoffScalar] = Field(
        default_factory=dict,
        description="Optional scalars (counts, hashes). Not claim or query text.",
    )

    @field_validator("producer", "stage_id", "run_id")
    @classmethod
    def _nonempty(cls, v: str) -> str:
        text = str(v).strip()
        if not text:
            raise ValueError("producer, stage_id, and run_id must be non-empty")
        return text

    @field_validator("extra")
    @classmethod
    def _scalar_extra(cls, v: dict[str, Any]) -> dict[str, HandoffScalar]:
        out: dict[str, HandoffScalar] = {}
        for key, val in v.items():
            if val is not None and not isinstance(val, (str, int, float, bool)):
                raise ValueError(
                    f"extra[{key!r}] must be a JSON scalar (str, int, float, bool, null)"
                )
            out[str(key)] = val
        return out

    @model_validator(mode="after")
    def _version(self) -> HandoffManifest:
        if self.schema_version != HANDOFF_SCHEMA_VERSION:
            raise ValueError(
                f"unsupported handoff schema {self.schema_version!r}; "
                f"expected {HANDOFF_SCHEMA_VERSION}"
            )
        names = [o.name for o in self.outputs]
        if len(names) != len(set(names)):
            raise ValueError("handoff outputs must have unique names")
        return self


class StageSpec(StrictModel):
    """One ordered stage. ``consumes`` is required (use [] on the first stage)."""

    stage_id: str
    artifact: str = Field(
        description="Artifact path or glob relative to the suite root. Not a domain pass name."
    )
    consumes: list[str] = Field(
        description="Output names from the previous stage. Required; [] on the first stage."
    )
    produces: list[str] = Field(description="Handoff filenames this stage must write.")

    @field_validator("stage_id", "artifact")
    @classmethod
    def _nonempty_ids(cls, v: str) -> str:
        text = str(v).strip()
        if not text:
            raise ValueError("stage_id and artifact must be non-empty")
        return text

    @field_validator("produces")
    @classmethod
    def _unique_produces(cls, v: list[str]) -> list[str]:
        names = [str(n).strip() for n in v]
        if any(not n for n in names):
            raise ValueError("produces names must be non-empty")
        if len(names) != len(set(names)):
            raise ValueError("produces names must be unique")
        return names

    @field_validator("consumes")
    @classmethod
    def _consume_names(cls, v: list[str]) -> list[str]:
        names = [str(n).strip() for n in v]
        if any(not n for n in names):
            raise ValueError("consumes names must be non-empty when present")
        if len(names) != len(set(names)):
            raise ValueError("consumes names must be unique")
        return names


class StageGraph(StrictModel):
    """Ordered stages plus the non-inferiority margin. Empty ``stages`` is valid (no splice)."""

    schema_version: str = STAGE_GRAPH_SCHEMA_VERSION
    stages: list[StageSpec] = Field(default_factory=list)
    epsilon: float | None = Field(
        default=None,
        description=(
            "Quality margin: candidate score must be >= reference score minus epsilon. "
            "Required when stages is non-empty. There is no silent default of 0."
        ),
    )
    reference_run: str | None = Field(
        default=None,
        description="Optional path to a reference AgentRunResult JSON. Not scientific gold.",
    )
    resource: list[str] = Field(
        default_factory=lambda: ["cost", "elapsed_seconds"],
        description="Resource fields that must be strictly lower. cost and/or elapsed_seconds.",
    )
    freeze_dir: str = Field(
        default="data/handoff_freeze",
        description="Gitignored directory for frozen handoff bodies (never git-add).",
    )

    @field_validator("resource")
    @classmethod
    def _resource(cls, v: list[str]) -> list[str]:
        allowed = set(RESOURCE_FIELDS)
        out: list[str] = []
        for name in v:
            if name not in allowed:
                raise ValueError(
                    f"unknown resource field {name!r}; expected one of {sorted(allowed)}"
                )
            if name not in out:
                out.append(name)
        if not out:
            raise ValueError("resource must list at least one of cost, elapsed_seconds")
        return out

    @model_validator(mode="after")
    def _chain(self) -> StageGraph:
        if self.schema_version != STAGE_GRAPH_SCHEMA_VERSION:
            raise ValueError(
                f"unsupported stage_graph schema {self.schema_version!r}; "
                f"expected {STAGE_GRAPH_SCHEMA_VERSION}"
            )
        if self.stages and self.epsilon is None:
            raise ValueError(
                "epsilon is required when stages is non-empty; there is no silent default of 0"
            )
        if self.epsilon is not None and self.epsilon < 0:
            raise ValueError("epsilon must be >= 0")
        ids = [s.stage_id for s in self.stages]
        if len(ids) != len(set(ids)):
            raise ValueError("stage_id values must be unique")
        for i, stage in enumerate(self.stages):
            if i == 0:
                if stage.consumes:
                    raise ValueError(f"stage {stage.stage_id!r}: first stage consumes must be []")
                continue
            prev = self.stages[i - 1]
            missing = set(stage.consumes) - set(prev.produces)
            unused = set(prev.produces) - set(stage.consumes)
            if missing:
                raise ValueError(
                    f"stage {stage.stage_id!r}: consumes {sorted(missing)} not produced by "
                    f"{prev.stage_id!r}"
                )
            if unused:
                raise ValueError(
                    f"stage {stage.stage_id!r}: must consume every output of {prev.stage_id!r}; "
                    f"missing {sorted(unused)}"
                )
        return self


def load_stage_graph(path: str | Path) -> StageGraph:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return StageGraph.model_validate(raw)


def load_handoff(path: str | Path) -> HandoffManifest:
    text = Path(path).read_text(encoding="utf-8")
    if path_suffix_json(path):
        return HandoffManifest.model_validate_json(text)
    return HandoffManifest.model_validate(yaml.safe_load(text))


def path_suffix_json(path: str | Path) -> bool:
    return Path(path).suffix.lower() == ".json"
