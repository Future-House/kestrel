"""Boundary validation for files served by the local API, and the API's own response shapes.

``run.json`` is validated with the backend's own model, ``kestrel.models.run.BenchRun``
(``kestrel.bench_run/v3``); v2 files are migrated to v3 on read (``migrate_run``), so the UI
only ever receives v3. Drift between a run file and the installed backend is reported as a
validation error (422) instead of reaching the UI. The runs list uses a lighter, tolerant head
model so one broken field does not hide a run from the list.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from kestrel.models import DataProvenance, Split
from kestrel.models.common import LEGACY_RESULTS_SCHEMA_VERSIONS, RESULTS_SCHEMA_VERSION
from kestrel.models.run import AgentRunsManifest, BenchRun

API_VERSION = "kestrel.api/v1"
# Readable run schemas: current + v2 (migrated on read). v1 is not served.
SUPPORTED_RUN_SCHEMAS = (RESULTS_SCHEMA_VERSION, LEGACY_RESULTS_SCHEMA_VERSIONS[0])

__all__ = [
    "API_VERSION",
    "SUPPORTED_RUN_SCHEMAS",
    "AgentRunsManifest",
    "BenchRun",
    "CaseInfo",
    "RunHead",
    "RunSummary",
]


class _Loose(BaseModel):
    model_config = ConfigDict(extra="allow")


def _check_run_schema(v: str) -> str:
    if v not in SUPPORTED_RUN_SCHEMAS:
        raise ValueError(
            f"unsupported run schema {v!r}; this Kestrel reads {', '.join(SUPPORTED_RUN_SCHEMAS)}"
        )
    return v


def check_run_schema(raw: object) -> str | None:
    """The file's schema_version if this Kestrel can read it; raises ValueError otherwise."""
    sv = raw.get("schema_version") if isinstance(raw, dict) else None
    return _check_run_schema(sv)  # type: ignore[arg-type]


class CaseInfo(_Loose):
    split: Split
    area: str = ""
    domain: str = ""


class _SummarySuite(_Loose):
    suite_id: str
    version: str
    provenance: DataProvenance
    cases: dict[str, CaseInfo]


class _SummaryConfig(_Loose):
    designers: list[str]
    aggregation: dict[str, JsonValue] | None = None


class RunHead(_Loose):
    """Light validation for the runs list: only what the list shows."""

    schema_version: str
    run_id: str
    created: str
    suite: _SummarySuite
    config: _SummaryConfig

    _schema = field_validator("schema_version")(_check_run_schema)


class RunSummary(BaseModel):
    run_id: str
    error: str | None = None
    schema_version: str | None = None
    created: str | None = None
    suite_id: str | None = None
    suite_version: str | None = None
    provenance: DataProvenance | None = None
    n_cases: int | None = None
    n_dev_cases: int | None = None
    n_heldout_cases: int | None = None
    designers: list[str] = Field(default_factory=list)
    has_aggregation: bool | None = None
