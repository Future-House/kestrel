"""Versioned schemas for audited synthetic-fixture builds."""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import Field, JsonValue, field_validator, model_validator

from kestrel.models import Construct
from kestrel.models.common import StrictModel, canonical_json
from kestrel.recipes.models import FieldMap, RecipeGrader, parse_recipe_yaml

SYNTHETIC_SPEC_SCHEMA_VERSION = "kestrel.synthetic_spec/v1"
SYNTHETIC_BUILD_SCHEMA_VERSION = "kestrel.synthetic_build/v1"
SYNTHETIC_AUDIT_SCHEMA_VERSION = "kestrel.synthetic_audit/v1"

_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class SyntheticTargetCase(StrictModel):
    """One pinned target case in a synthetic specification (ground-truth/edge-case matrix)."""

    item_id: str
    target: dict[str, JsonValue]
    edge_cases: list[str] = Field(default_factory=list)
    expected_behavior: str = "extract"
    params: dict[str, JsonValue] = Field(default_factory=dict)

    @field_validator("item_id")
    @classmethod
    def _check_id(cls, v: str) -> str:
        if not _SLUG.match(v):
            raise ValueError(f"invalid synthetic item_id {v!r}")
        return v


class SyntheticSpec(StrictModel):
    """Pinned, domain-agnostic specification for synthetic fixture generation."""

    schema_version: str = SYNTHETIC_SPEC_SCHEMA_VERSION
    spec_id: str
    case_id: str
    title: str = ""
    description: str = ""
    license: str = "CC0-1.0"
    seed: int = 0
    cases: list[SyntheticTargetCase] = Field(min_length=1)
    map: FieldMap
    grader: RecipeGrader
    constructs: list[Construct] = Field(default_factory=list)
    known_gaps: list[str] = Field(default_factory=list)

    @field_validator("schema_version")
    @classmethod
    def _check_version(cls, v: str) -> str:
        if v != SYNTHETIC_SPEC_SCHEMA_VERSION:
            raise ValueError(f"Unsupported synthetic spec schema {v!r}")
        return v

    @field_validator("spec_id")
    @classmethod
    def _check_spec_id(cls, v: str) -> str:
        if not _SLUG.match(v):
            raise ValueError(f"invalid spec_id {v!r}")
        return v

    @model_validator(mode="after")
    def _unique_cases(self) -> SyntheticSpec:
        ids = [c.item_id for c in self.cases]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate item_id in synthetic spec cases")
        return self

    def canonical(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True)

    def spec_sha256(self) -> str:
        payload = canonical_json(self.canonical()).encode("utf-8")
        return "sha256:" + hashlib.sha256(payload).hexdigest()


class GeneratorProvenance(StrictModel):
    """Model, prompt, seed, and spend provenance for one generated synthetic candidate."""

    model: str
    prompt_id: str
    prompt_sha256: str | None = None
    seed: int | None = None
    cost_usd: float | None = Field(default=None, ge=0.0)
    wall_time_seconds: float | None = Field(default=None, ge=0.0)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    uses_paid_api: bool = False
    metadata: dict[str, JsonValue] = Field(default_factory=dict)
    notes: str = ""


class GeneratedCandidate(StrictModel):
    """Candidate fixture returned by a project-supplied ``generator_fn``."""

    item_id: str
    row: dict[str, JsonValue]
    files: dict[str, str | bytes] = Field(default_factory=dict)
    provenance: GeneratorProvenance


class CheckVerdict(StrictModel):
    """Independent verification verdict returned by a project-supplied ``checker_fn``."""

    passed: bool
    entails_target: bool
    leakage_flags: list[str] = Field(default_factory=list)
    defect_flags: list[str] = Field(default_factory=list)
    checker_model: str | None = None
    checker_version: str = ""
    detail: str = ""


SyntheticItemStatus = Literal["passed", "failed_check", "generation_failed", "not_generated"]


class SyntheticItemRecord(StrictModel):
    """Audited record for one target case through generate -> verify (never silently dropped)."""

    item_id: str
    status: SyntheticItemStatus
    target: dict[str, JsonValue]
    edge_cases: list[str] = Field(default_factory=list)
    expected_behavior: str = "extract"
    row: dict[str, JsonValue] | None = None
    candidate_sha256: str | None = None
    bundle_relpath: str | None = None
    bundle_sha256: str | None = None
    file_sha256: dict[str, str] = Field(default_factory=dict)
    provenance: GeneratorProvenance | None = None
    checker: CheckVerdict | None = None
    builtin_failures: list[str] = Field(default_factory=list)
    model_separation_warning: str | None = None
    drop_reason: str | None = None


class SyntheticBuildCounts(StrictModel):
    spec_total: int
    generated: int
    generation_failed: int
    not_generated: int
    checked: int
    passed: int
    failed: int
    dropped_total: int
    pass_rate: float | None = None


class SyntheticBudgetRecord(StrictModel):
    allow_paid_api: bool = False
    max_usd: float | None = None
    max_wall_s: float | None = None
    spent_usd: float = 0.0
    elapsed_seconds: float = 0.0
    stop_reason: str | None = None


class SyntheticBuildRecord(StrictModel):
    """Audited output of ``kestrel synthetic build`` (written as ``build.json``)."""

    schema_version: str = SYNTHETIC_BUILD_SCHEMA_VERSION
    built_at: str = Field(default_factory=lambda: dt.datetime.now(dt.UTC).isoformat())
    spec_id: str
    case_id: str
    spec_sha256: str
    spec_file_sha256: str
    spec: SyntheticSpec
    seed: int = 0
    generator_ref: str
    checker_ref: str
    budget: SyntheticBudgetRecord
    counts: SyntheticBuildCounts
    items: list[SyntheticItemRecord] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    def surviving_items(self) -> list[SyntheticItemRecord]:
        return [item for item in self.items if item.status == "passed"]


def load_synthetic_spec(path: str | Path) -> tuple[SyntheticSpec, str]:
    """Load a YAML or JSON ``SyntheticSpec`` and return ``(spec, raw_file_sha256)``."""
    p = Path(path)
    raw_bytes = p.read_bytes()
    file_hash = "sha256:" + hashlib.sha256(raw_bytes).hexdigest()
    raw = parse_recipe_yaml(raw_bytes.decode("utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"synthetic spec {path} must be a mapping")
    return SyntheticSpec.model_validate(raw), file_hash


def dump_synthetic_spec(spec: SyntheticSpec, path: str | Path) -> None:
    Path(path).write_text(
        yaml.safe_dump(spec.canonical(), sort_keys=False, allow_unicode=True), encoding="utf-8"
    )
