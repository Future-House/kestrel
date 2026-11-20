/**
 * Wire protocols as zod schemas, mirroring `kestrel/api/protocol.py` (parity-tested against the
 * backend JSON Schema snapshots in ./schemas/{chat_events,api_events}.schema.json).
 *
 * - `kestrel.api_events/v1`: SSE `GET /api/events` (file_changed, job_status, heartbeat).
 * - `kestrel.chat/v1`: events from a chat engine, and the messages the UI sends back.
 *
 * There is deliberately NO chat event or client message for scientific approvals (variant
 * approval, review gates, pre-registration lock): those are panel buttons only.
 */
import { z } from 'zod';

export const API_EVENTS_SCHEMA = 'kestrel.api_events/v1';
export const CHAT_PROTOCOL = 'kestrel.chat/v1';

const str = z.string();

// ---------------------------------------------------------------- file / job events
export const JobState = z.enum(['queued', 'running', 'done', 'failed', 'cancelled']);
export const FileChanged = z.strictObject({
  type: z.literal('file_changed'),
  path: str,
  sha256: str.nullable(),
  by: z.enum(['api', 'external']),
});
export const JobStatus = z.strictObject({
  type: z.literal('job_status'),
  run_id: str,
  state: JobState,
});
export const Heartbeat = z.strictObject({ type: z.literal('heartbeat'), ts: str });
export const ApiEvent = z.discriminatedUnion('type', [FileChanged, JobStatus, Heartbeat]);

// ---------------------------------------------------------------- chat: engine -> UI
const chatBase = {
  protocol: z.literal(CHAT_PROTOCOL),
  session_id: str,
  seq: z.number().int().min(0),
  ts: str,
};

export const UserMessageEvent = z.strictObject({
  ...chatBase,
  type: z.literal('user_message'),
  turn_id: str,
  text: str,
});
export const AssistantDelta = z.strictObject({
  ...chatBase,
  type: z.literal('assistant_delta'),
  turn_id: str,
  message_id: str,
  text: str,
});
export const AssistantMessage = z.strictObject({
  ...chatBase,
  type: z.literal('assistant_message'),
  turn_id: str,
  message_id: str,
  text: str,
});
export const ToolState = z.enum(['running', 'done', 'error', 'denied']);
export const ToolCall = z.strictObject({
  ...chatBase,
  type: z.literal('tool_call'),
  turn_id: str,
  id: str,
  name: str,
  args_summary: str,
  state: ToolState,
  result_summary: str.nullable(),
});
export const PermissionKind = z.enum(['write', 'run', 'network', 'paid']);
export const PermissionCost = z.strictObject({
  description: str,
  estimate_usd: z.number().nullable(),
});
export const PermissionRequest = z.strictObject({
  ...chatBase,
  type: z.literal('permission_request'),
  turn_id: str,
  id: str,
  kind: PermissionKind,
  summary: str,
  cost: PermissionCost.nullable(),
});
export const FilesTouched = z.strictObject({
  ...chatBase,
  type: z.literal('files_touched'),
  turn_id: str,
  paths: z.array(str),
});
export const ChatError = z.strictObject({
  ...chatBase,
  type: z.literal('error'),
  turn_id: str.nullable(),
  code: str,
  message: str,
  recoverable: z.boolean(),
});
export const TurnEndReason = z.enum(['complete', 'cancelled', 'error', 'turn_cap', 'session_cap']);
export const TurnEnd = z.strictObject({
  ...chatBase,
  type: z.literal('turn_end'),
  turn_id: str,
  reason: TurnEndReason,
});
export const ChatEvent = z.discriminatedUnion('type', [
  UserMessageEvent,
  AssistantDelta,
  AssistantMessage,
  ToolCall,
  PermissionRequest,
  FilesTouched,
  ChatError,
  TurnEnd,
]);

// ---------------------------------------------------------------- chat: UI -> engine
export const UserMessage = z.strictObject({
  type: z.literal('user_message'),
  text: str.min(1).max(20_000),
});
export const PermissionResponse = z.strictObject({
  type: z.literal('permission_response'),
  id: str,
  decision: z.enum(['allow', 'deny']),
});
export const Cancel = z.strictObject({ type: z.literal('cancel') });
export const ChatClientMessage = z.discriminatedUnion('type', [
  UserMessage,
  PermissionResponse,
  Cancel,
]);

export type JobState = z.infer<typeof JobState>;
export type ApiEvent = z.infer<typeof ApiEvent>;
export type FileChanged = z.infer<typeof FileChanged>;
export type ChatEvent = z.infer<typeof ChatEvent>;
export type ToolCall = z.infer<typeof ToolCall>;
export type PermissionRequest = z.infer<typeof PermissionRequest>;
export type TurnEndReason = z.infer<typeof TurnEndReason>;
export type ChatClientMessage = z.infer<typeof ChatClientMessage>;
