"""Shared primitives: schema versions, enums, stable identifiers, intervention records."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, JsonValue

# v2 (M1): AgentSpec + checkable acceptance criteria. v1 files are migrated on load.
DESIGN_REQUEST_SCHEMA_VERSION = "kestrel.design_request/v2"
LEGACY_DESIGN_REQUEST_SCHEMA_VERSIONS = ("kestrel.design_request/v1",)
# v2 (M1): generation.baseline -> generation.designer; recipe + review records. v1 migrated.
ARTIFACT_SCHEMA_VERSION = "kestrel.evaluation_artifact/v2"
LEGACY_ARTIFACT_SCHEMA_VERSIONS = ("kestrel.evaluation_artifact/v1",)
# run.json. v2 (M1): outcomes keyed by designer; direction-aware variant detections; metric
# tiers. v3 (M3.5): pydantic model (models/run.py), structured caveats, input snapshots, git
# commit null unless a SHA. v1/v2 migrated on read.
RESULTS_SCHEMA_VERSION = "kestrel.bench_run/v3"
LEGACY_RESULTS_SCHEMA_VERSIONS = ("kestrel.bench_run/v2", "kestrel.bench_run/v1")


class StrictModel(BaseModel):
    """Base model that rejects unknown fields so schema drift is caught early."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Split(StrEnum):
    """Development cases may be inspected while building methods; held-out cases may not."""

    DEV = "dev"
    HELDOUT = "heldout"


class DataProvenance(StrEnum):
    """Where a benchmark case or task item came from. Never mislabel synthetic data as real.

    - ``synthetic_fixture``: maintainer-written test data; only for testing Kestrel itself.
    - ``public_dataset``: an openly released dataset (e.g. on the HF Hub) at a pinned revision.
    - ``expert_authored``: written by a domain expert for this purpose.
    - ``real_permissioned``: real researcher material used with written permission.
    - ``generated``: produced by a model (from scratch, not derived from a real item). Must
      record the generator; does not count as ground truth until expert-reviewed.
    """

    SYNTHETIC_FIXTURE = "synthetic_fixture"
    REAL_PERMISSIONED = "real_permissioned"
    PUBLIC_DATASET = "public_dataset"
    EXPERT_AUTHORED = "expert_authored"
    GENERATED = "generated"


class ConstructKind(StrEnum):
    """What kind of ability a task primarily exercises (used for construct-validity checks)."""

    REASONING = "reasoning"
    FACTUAL_RECALL = "factual_recall"
    PROCEDURAL = "procedural"
    TOOL_USE = "tool_use"
    CODING = "coding"
    UNKNOWN = "unknown"


class ManualIntervention(StrictModel):
    """One logged human action (variant approval, review-gate decision, edit).

    Interventions are counted for researcher-efficiency metrics and make every human
    judgment that shaped an evaluation auditable.
    """

    timestamp: str = Field(default_factory=lambda: dt.datetime.now(dt.UTC).isoformat())
    actor: str = Field(description="e.g. 'expert:<handle>'. Never invented by Kestrel.")
    action: str = Field(description="e.g. 'approve_variant', 'reject_variant', 'approve_review'")
    target: str
    details: dict[str, JsonValue] = Field(default_factory=dict)


def canonical_json(value: Any) -> str:
    """Canonical JSON (sorted keys, no whitespace) for hashing."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def stable_hash(*parts: Any, length: int = 16) -> str:
    """Unambiguous content hash of ordered parts (("ab","c") != ("a","bc"))."""
    digest = hashlib.sha256(canonical_json(list(parts)).encode("utf-8")).hexdigest()
    return digest[:length]


def sha256_text(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
