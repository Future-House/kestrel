"""Wire protocols shared by Python and HTTP clients, available in the base install.

1. **API events** (``GET /api/events``, SSE, workspace-scoped), ``kestrel.api_events/v1``:
   ``file_changed {path, sha256, by}``, ``job_status {run_id, state}``, ``heartbeat``.
2. **Chat** (``kestrel.chat/v1``): events relayed from a chat engine to the client
   (``ChatEvent``) and messages the client sends back (``ChatClientMessage``).

There is deliberately NO chat event or client message for scientific approvals (variant
approval, review gates, pre-registration lock): those happen only through panel buttons by a
person and are enforced in the backend (see ``kestrel.agent_session``). Permission approvals
(``permission_request`` / ``permission_response``) only let the agent *do* something.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from kestrel.models.common import StrictModel

API_EVENTS_SCHEMA_VERSION = "kestrel.api_events/v1"
CHAT_PROTOCOL = "kestrel.chat/v1"

# ---------------------------------------------------------------- file / job events

JobState = Literal["queued", "running", "done", "failed", "cancelled"]


class FileChanged(StrictModel):
    type: Literal["file_changed"] = "file_changed"
    path: str = Field(description="Workspace-relative POSIX path.")
    sha256: str | None = Field(description="New content hash; null if the file was deleted.")
    by: Literal["api", "external"] = Field(
        description="'api' = written through this server; 'external' = agent, editor, or CLI."
    )


class JobStatus(StrictModel):
    type: Literal["job_status"] = "job_status"
    run_id: str
    state: JobState


class Heartbeat(StrictModel):
    type: Literal["heartbeat"] = "heartbeat"
    ts: str


ApiEvent = Annotated[FileChanged | JobStatus | Heartbeat, Field(discriminator="type")]
api_event_adapter: TypeAdapter[FileChanged | JobStatus | Heartbeat] = TypeAdapter(ApiEvent)


class ApiEventsSchema(StrictModel):
    """Schema carrier for ``kestrel schema api-events`` (not a payload)."""

    schema_version: Literal["kestrel.api_events/v1"] = "kestrel.api_events/v1"
    event: ApiEvent


# ---------------------------------------------------------------- chat: engine -> client


class _ChatBase(StrictModel):
    protocol: Literal["kestrel.chat/v1"] = CHAT_PROTOCOL
    session_id: str
    seq: int = Field(ge=0, description="Monotonic per session; SSE id; used to resume.")
    ts: str


class UserMessageEvent(_ChatBase):
    type: Literal["user_message"] = "user_message"
    turn_id: str
    text: str


class AssistantDelta(_ChatBase):
    type: Literal["assistant_delta"] = "assistant_delta"
    turn_id: str
    message_id: str
    text: str = Field(description="Appended to the message being streamed.")


class AssistantMessage(_ChatBase):
    type: Literal["assistant_message"] = "assistant_message"
    turn_id: str
    message_id: str
    text: str = Field(description="The complete message (supersedes its deltas).")


ToolState = Literal["running", "done", "error", "denied"]


class ToolCall(_ChatBase):
    type: Literal["tool_call"] = "tool_call"
    turn_id: str
    id: str
    name: str
    args_summary: str
    state: ToolState
    result_summary: str | None = None


PermissionKind = Literal["write", "run", "network", "paid"]


class PermissionCost(StrictModel):
    description: str
    estimate_usd: float | None = Field(default=None, description="null = unknown; never invented.")


class PermissionRequest(_ChatBase):
    type: Literal["permission_request"] = "permission_request"
    turn_id: str
    id: str
    kind: PermissionKind
    summary: str
    cost: PermissionCost | None = None


class FilesTouched(_ChatBase):
    type: Literal["files_touched"] = "files_touched"
    turn_id: str
    paths: list[str] = Field(description="Workspace-relative POSIX paths.")


class ChatError(_ChatBase):
    type: Literal["error"] = "error"
    turn_id: str | None = None
    code: str
    message: str
    recoverable: bool = False


TurnEndReason = Literal["complete", "cancelled", "error", "turn_cap", "session_cap"]


class TurnEnd(_ChatBase):
    type: Literal["turn_end"] = "turn_end"
    turn_id: str
    reason: TurnEndReason


ChatEvent = Annotated[
    UserMessageEvent
    | AssistantDelta
    | AssistantMessage
    | ToolCall
    | PermissionRequest
    | FilesTouched
    | ChatError
    | TurnEnd,
    Field(discriminator="type"),
]
chat_event_adapter: TypeAdapter[
    UserMessageEvent
    | AssistantDelta
    | AssistantMessage
    | ToolCall
    | PermissionRequest
    | FilesTouched
    | ChatError
    | TurnEnd
] = TypeAdapter(ChatEvent)

# ---------------------------------------------------------------- chat: client -> engine


class UserMessage(StrictModel):
    type: Literal["user_message"] = "user_message"
    text: str = Field(min_length=1, max_length=20_000)


class PermissionResponse(StrictModel):
    type: Literal["permission_response"] = "permission_response"
    id: str
    decision: Literal["allow", "deny"]


class Cancel(StrictModel):
    type: Literal["cancel"] = "cancel"


ChatClientMessage = Annotated[
    UserMessage | PermissionResponse | Cancel, Field(discriminator="type")
]
client_message_adapter: TypeAdapter[UserMessage | PermissionResponse | Cancel] = TypeAdapter(
    ChatClientMessage
)


class ChatProtocolSchema(StrictModel):
    """Schema carrier for ``kestrel schema chat-events`` (not a payload).

    ``server_event``: what the engine sends; ``client_message``: what the client sends back.
    """

    protocol: Literal["kestrel.chat/v1"] = CHAT_PROTOCOL
    server_event: ChatEvent
    client_message: ChatClientMessage


ChatMode = Literal["design", "analysis", "workspace", "comparison-review"]
