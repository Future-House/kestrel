"""Repeatable agent runs: per-replicate rows and group spread. Schema ``kestrel.batch_run/v1``."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from kestrel.models.common import StrictModel
from kestrel.models.results import MetricStatus

BATCH_RUN_SCHEMA_VERSION = "kestrel.batch_run/v1"


class ScalarStats(StrictModel):
    n: int = Field(ge=0)
    n_missing: int = Field(default=0, ge=0)
    mean: float | None = None
    stdev: float | None = Field(
        default=None, description="Sample standard deviation. Null when n < 2."
    )
    min: float | None = None
    max: float | None = None
    range: float | None = None


class BatchItem(StrictModel):
    artifact: str
    artifact_id: str
    case_id: str | None = None
    replicate: int = Field(ge=1)
    status: str
    mean_score: float | None = None
    file_json_score: float | None = None
    file_json_passed: bool | None = None
    file_json_status: MetricStatus | None = None
    cost_amount: float | None = None
    input_tokens: float | None = None
    output_tokens: float | None = None
    token_subtotal: float | None = None
    elapsed_seconds: float | None = None
    complete_log: str | None = None
    result_path: str | None = None
    incomplete_reason: str | None = None


class GroupStats(StrictModel):
    key: str
    n: int = Field(ge=0)
    score: ScalarStats
    file_json_score: ScalarStats
    cost_amount: ScalarStats
    token_subtotal: ScalarStats
    elapsed_seconds: ScalarStats
    n_distinct_file_json_scores: int | None = None
    file_json_outcomes_agree: bool | None = None


class BatchRun(StrictModel):
    schema_version: str = BATCH_RUN_SCHEMA_VERSION
    repeats: int = Field(ge=1)
    require_handoff: bool = False
    max_replacement_attempts: int = Field(default=0, ge=0)
    max_batch_usd: float | None = None
    spent_usd: float | None = None
    stopped_reason: str | None = None
    acquisition_state: Literal["running", "published", "diagnostic"] | None = None
    items: list[BatchItem] = Field(default_factory=list)
    groups: list[GroupStats] = Field(default_factory=list)
