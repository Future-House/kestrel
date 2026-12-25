"""Common observations and source identity for saved research sessions."""

from dataclasses import dataclass
from typing import Literal

from pydantic import Field

from kestrel.models.common import StrictModel
from kestrel.models.usage import UsageSnapshot
from kestrel.verification import Audit


class RecordRef(StrictModel):
    line: int
    sha256: str


class RecordedAdvisory(StrictModel):
    message: str = Field(min_length=1, max_length=4096)
    record: RecordRef
    recorded_at: str | None = None


class RecordedToolCall(StrictModel):
    id: str
    name: str


class ArtifactVersion(StrictModel):
    path: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    operation: Literal["read", "write", "edit"]


class ModelTelemetry(StrictModel):
    requested_provider: str | None = None
    requested_model: str | None = None
    reported_provider: str | None = None
    reported_model: str | None = None
    fallback_model: str | None = None
    stop_reason: str | None = None
    explicit_refusal: str | None = None
    truncated: bool | None = None
    request_record: RecordRef | None = None
    signal_record: RecordRef | None = None


class Observation(StrictModel):
    id: str
    parent_id: str | None
    record: RecordRef
    origin: Literal["harness_recorded", "kestrel_reported"] = "harness_recorded"
    kind: str
    recorded_at: str | None = None
    usage: UsageSnapshot | None = None
    model_telemetry: ModelTelemetry | None = None
    thinking_level: str | None = None
    tool_calls: list[RecordedToolCall] | None = None
    tool_name: str | None = None
    tool_command: str | None = None
    tool_path: str | None = None
    tool_exit_code: int | None = None
    workspace_path: str | None = None
    tool_call_id: str | None = None
    tool_result_id: str | None = None
    failed: bool | None = None
    tool_denial: str | None = None
    excluded_usage: bool = False
    audit: Audit | None = None
    advisory: RecordedAdvisory | None = None
    monitor_outcome: Literal["checked", "no_matching_subject", "unavailable"] | None = None
    probe_elapsed_seconds: float | None = None
    monitor_reason: str | None = None
    monitor_path: str | None = None
    artifact: ArtifactVersion | None = None


@dataclass(frozen=True)
class ObservedSession:
    """In-memory ingestion result; the original session remains the source of record."""

    source_format: str
    session_id: str
    source_path: str
    source_prefix_sha256: str
    complete_lines: int
    ignored_partial_tail: bool
    observations: list[Observation]
    has_parent_session: bool = False
    workspace: str | None = None
    # A subagent saves its own transcript. Its parent launched it through this tool call.
    parent_session_id: str | None = None
    parent_tool_call_id: str | None = None
    label: str | None = None
