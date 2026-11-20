/** Chat client: session API, SSE subscription, and the pure transcript reducer. */
import { z } from 'zod';
import { ApiUnavailableError } from './api';
import { ChatEvent, type ChatClientMessage, type ChatEvent as ChatEventT } from './protocols';
import { post } from './workspaceApi';
import { parseWithDrift } from './validate';
import type { PermissionRequest, ToolCall, TurnEndReason } from './protocols';

export const ChatMode = z.enum(['design', 'analysis', 'workspace']);
export type ChatMode = z.infer<typeof ChatMode>;

export const ChatLimits = z.strictObject({
  max_turns: z.number().int(),
  max_session_minutes: z.number(),
  max_cost_usd: z.number(),
});
export type ChatLimits = z.infer<typeof ChatLimits>;

export const ChatSessionInfo = z.strictObject({
  session_id: z.string(),
  engine: z.enum(['replay', 'ldp', 'pi']),
  mode: ChatMode,
  live: z.boolean(),
  mode_label: z.string(),
  scenarios: z.array(z.string()),
  limits: ChatLimits,
});
export type ChatSessionInfo = z.infer<typeof ChatSessionInfo>;

export const ChatCapabilities = z.strictObject({
  engine: z.enum(['replay', 'ldp', 'pi']).nullable(),
  live_allowed: z.boolean(),
  scenarios: z.array(z.string()),
  limits: ChatLimits,
  budget_notice: z.string().nullable(),
});
export type ChatCapabilities = z.infer<typeof ChatCapabilities>;

export async function fetchChatCapabilities(signal?: AbortSignal): Promise<ChatCapabilities> {
  const res = await fetch('/api/chat', { signal, headers: { Accept: 'application/json' } });
  if (!res.ok) throw new ApiUnavailableError(`HTTP ${res.status}`);
  return parseWithDrift(ChatCapabilities, await res.json(), { what: 'chat capabilities' }).value;
}

export async function createChatSession(opts: {
  mode: ChatMode;
  scenario?: string;
  budgetConfirmed?: boolean;
}): Promise<ChatSessionInfo> {
  const raw = await post('/api/chat/sessions', 'chat session', {
    mode: opts.mode,
    scenario: opts.scenario ?? null,
    budget_confirmed: opts.budgetConfirmed ?? false,
  });
  return parseWithDrift(ChatSessionInfo, raw, { what: 'chat session' }).value;
}

export async function sendChat(sessionId: string, msg: ChatClientMessage): Promise<void> {
  await post(`/api/chat/sessions/${encodeURIComponent(sessionId)}/messages`, 'chat message', msg);
}

export const MAX_CHAT_UPLOAD_BYTES = 4 * 1024 * 1024;

export const ChatUploadResult = z.strictObject({
  path: z.string(),
  bytes: z.number().int(),
  sha256: z.string(),
});
export type ChatUploadResult = z.infer<typeof ChatUploadResult>;

export async function uploadChatFile(name: string, bytes: Uint8Array): Promise<ChatUploadResult> {
  let binary = '';
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  const raw = await post('/api/chat/uploads', 'chat upload', {
    name,
    content_b64: btoa(binary),
  });
  return parseWithDrift(ChatUploadResult, raw, { what: 'chat upload' }).value;
}

export async function fetchChatTrace(
  sessionId: string,
  signal?: AbortSignal
): Promise<{ session_id: string; engine: string; mode: string; events: unknown[] }> {
  const res = await fetch(`/api/chat/sessions/${encodeURIComponent(sessionId)}/trace`, {
    signal,
    headers: { Accept: 'application/json' },
  });
  if (!res.ok) throw new ApiUnavailableError(`HTTP ${res.status}`);
  const raw: unknown = await res.json();
  if (!raw || typeof raw !== 'object' || !Array.isArray((raw as { events?: unknown }).events)) {
    throw new ApiUnavailableError('chat trace is not JSON');
  }
  const body = raw as {
    session_id: string;
    engine: string;
    mode: string;
    events: unknown[];
  };
  return body;
}

/** Subscribe to a session's events. Off-protocol events are dropped and reported. */
export function subscribeChat(
  sessionId: string,
  onEvent: (e: ChatEventT) => void,
  onProblem: (msg: string) => void
): () => void {
  if (typeof EventSource === 'undefined') return () => {};
  const es = new EventSource(`/api/chat/sessions/${encodeURIComponent(sessionId)}/events`);
  es.onmessage = m => {
    try {
      const parsed = ChatEvent.safeParse(JSON.parse(String(m.data)));
      if (parsed.success) onEvent(parsed.data);
      else onProblem(`dropped an off-protocol chat event: ${parsed.error.issues[0]?.message}`);
    } catch {
      onProblem('dropped a chat event that was not JSON');
    }
  };
  es.onerror = () => onProblem('chat stream interrupted; reconnecting');
  return () => es.close();
}

// ---------------------------------------------------------------- transcript reducer
export type Resolution = 'pending' | 'allowed' | 'denied' | 'expired';

export type ChatItem =
  | { kind: 'user'; key: string; turnId: string; text: string }
  | {
      kind: 'assistant';
      key: string;
      turnId: string;
      messageId: string;
      text: string;
      streaming: boolean;
    }
  | { kind: 'tool'; key: string; turnId: string; call: ToolCall }
  | {
      kind: 'permission';
      key: string;
      turnId: string;
      request: PermissionRequest;
      resolution: Resolution;
    }
  | { kind: 'files'; key: string; turnId: string; paths: string[] }
  | {
      kind: 'error';
      key: string;
      turnId: string | null;
      code: string;
      message: string;
      recoverable: boolean;
    }
  | { kind: 'turn_end'; key: string; turnId: string; reason: TurnEndReason };

export interface ChatState {
  items: ChatItem[];
  lastSeq: number;
  /** A turn is in progress (between user_message and turn_end). */
  busy: boolean;
}

export const initialChatState: ChatState = { items: [], lastSeq: -1, busy: false };

export type ChatAction =
  | { type: 'send_pending'; id: string; text: string }
  | { type: 'send_failed'; id: string }
  | { type: 'event'; event: ChatEventT }
  | { type: 'permission_sent'; id: string; decision: 'allow' | 'deny' }
  /** The answer could not be delivered: the request is open again. */
  | { type: 'permission_failed'; id: string }
  | { type: 'reset' };

export function chatReducer(state: ChatState, action: ChatAction): ChatState {
  if (action.type === 'reset') return initialChatState;
  if (action.type === 'send_pending') {
    return {
      ...state,
      busy: true,
      items: [...state.items, { kind: 'user', key: action.id, turnId: action.id, text: action.text }],
    };
  }
  if (action.type === 'send_failed') {
    const items = state.items.filter(it => it.key !== action.id);
    return items.length === state.items.length ? state : { ...state, items, busy: false };
  }
  if (action.type === 'permission_sent') {
    return {
      ...state,
      items: state.items.map(it =>
        it.kind === 'permission' && it.request.id === action.id && it.resolution === 'pending'
          ? { ...it, resolution: action.decision === 'allow' ? 'allowed' : 'denied' }
          : it
      ),
    };
  }
  if (action.type === 'permission_failed') {
    return {
      ...state,
      items: state.items.map(it =>
        it.kind === 'permission' &&
        it.request.id === action.id &&
        (it.resolution === 'allowed' || it.resolution === 'denied')
          ? { ...it, resolution: 'pending' }
          : it
      ),
    };
  }
  const e = action.event;
  if (e.seq <= state.lastSeq) return state; // reconnect replays are idempotent
  const next: ChatState = { ...state, lastSeq: e.seq };
  const items = [...state.items];
  switch (e.type) {
    case 'user_message': {
      const pending = items.findIndex(it => it.kind === 'user' && it.key.startsWith('pending-'));
      const message: ChatItem = { kind: 'user', key: `u-${e.seq}`, turnId: e.turn_id, text: e.text };
      if (pending >= 0) items[pending] = message;
      else items.push(message);
      return { ...next, items, busy: true };
    }
    case 'assistant_delta': {
      const i = items.findIndex(it => it.kind === 'assistant' && it.messageId === e.message_id);
      const cur = items[i];
      if (cur && cur.kind === 'assistant') items[i] = { ...cur, text: cur.text + e.text };
      else
        items.push({
          kind: 'assistant',
          key: `a-${e.message_id}`,
          turnId: e.turn_id,
          messageId: e.message_id,
          text: e.text,
          streaming: true,
        });
      return { ...next, items };
    }
    case 'assistant_message': {
      const i = items.findIndex(it => it.kind === 'assistant' && it.messageId === e.message_id);
      const msg: ChatItem = {
        kind: 'assistant',
        key: `a-${e.message_id}`,
        turnId: e.turn_id,
        messageId: e.message_id,
        text: e.text,
        streaming: false,
      };
      if (i >= 0) items[i] = msg;
      else items.push(msg);
      return { ...next, items };
    }
    case 'tool_call': {
      const i = items.findIndex(it => it.kind === 'tool' && it.call.id === e.id);
      const it: ChatItem = { kind: 'tool', key: `t-${e.id}`, turnId: e.turn_id, call: e };
      if (i >= 0) items[i] = it;
      else items.push(it);
      return { ...next, items };
    }
    case 'permission_request':
      items.push({
        kind: 'permission',
        key: `p-${e.id}`,
        turnId: e.turn_id,
        request: e,
        resolution: 'pending',
      });
      return { ...next, items };
    case 'files_touched':
      items.push({ kind: 'files', key: `f-${e.seq}`, turnId: e.turn_id, paths: e.paths });
      return { ...next, items };
    case 'error':
      items.push({
        kind: 'error',
        key: `e-${e.seq}`,
        turnId: e.turn_id,
        code: e.code,
        message: e.message,
        recoverable: e.recoverable,
      });
      return { ...next, items };
    case 'turn_end': {
      const closed = items.map((it): ChatItem => {
        if (it.turnId !== e.turn_id) return it;
        if (it.kind === 'assistant') return { ...it, streaming: false };
        if (it.kind === 'permission' && it.resolution === 'pending')
          return { ...it, resolution: 'expired' };
        return it;
      });
      closed.push({ kind: 'turn_end', key: `x-${e.seq}`, turnId: e.turn_id, reason: e.reason });
      return { ...next, items: closed, busy: false };
    }
  }
}

export const CHAT_EXPORT_BANNER = '--- kestrel.chat/v1 ---';

function transcriptFromEvents(events: unknown[]): string[] {
  const lines: string[] = [];
  const openAsst = new Map<string, string>();
  const emitted = new Set<string>();
  const flush = (id: string) => {
    if (emitted.has(id)) return;
    lines.push(`Assistant: ${openAsst.get(id) ?? ''}`);
    emitted.add(id);
  };
  for (const raw of events) {
    if (!raw || typeof raw !== 'object') continue;
    const event = raw as Record<string, unknown>;
    const kind = event.type;
    if (kind === 'user_message') lines.push(`You: ${String(event.text ?? '')}`);
    else if (kind === 'assistant_delta') {
      const id = String(event.message_id ?? '');
      openAsst.set(id, (openAsst.get(id) ?? '') + String(event.text ?? ''));
    } else if (kind === 'assistant_message') {
      const id = String(event.message_id ?? '');
      openAsst.set(id, String(event.text ?? ''));
      flush(id);
    } else if (kind === 'tool_call') {
      const summary = String(event.result_summary ?? event.args_summary ?? '');
      lines.push(`Tool ${String(event.name ?? '')} (${String(event.state ?? '')}): ${summary}`);
    } else if (kind === 'permission_request') {
      lines.push(`Permission: ${String(event.summary ?? '')}`);
    } else if (kind === 'files_touched') {
      const paths = Array.isArray(event.paths) ? event.paths.map(String) : [];
      lines.push(`Files: ${paths.join(', ')}`);
    } else if (kind === 'error') {
      lines.push(`Error ${String(event.code ?? '')}: ${String(event.message ?? '')}`);
    } else if (kind === 'turn_end') {
      for (const id of openAsst.keys()) flush(id);
      lines.push(`Turn end: ${String(event.reason ?? '')}`);
    }
  }
  for (const id of openAsst.keys()) flush(id);
  return lines;
}

function transcriptFromItems(items: ChatItem[]): string[] {
  const lines: string[] = [];
  for (const it of items) {
    switch (it.kind) {
      case 'user':
        lines.push(`You: ${it.text}`);
        break;
      case 'assistant':
        lines.push(`Assistant: ${it.text}`);
        break;
      case 'tool':
        lines.push(
          `Tool ${it.call.name} (${it.call.state}): ${it.call.result_summary ?? it.call.args_summary}`
        );
        break;
      case 'permission':
        lines.push(`Permission (${it.resolution}): ${it.request.summary}`);
        break;
      case 'files':
        lines.push(`Files: ${it.paths.join(', ')}`);
        break;
      case 'error':
        lines.push(`Error ${it.code}: ${it.message}`);
        break;
      case 'turn_end':
        lines.push(`Turn end: ${it.reason}`);
        break;
    }
  }
  return lines;
}

export function formatChatExport(opts: {
  sessionId?: string | null;
  engine?: string | null;
  mode?: string | null;
  events?: unknown[];
  items?: ChatItem[];
}): string {
  const lines: string[] = [];
  if (opts.sessionId) lines.push(`session_id: ${opts.sessionId}`);
  if (opts.engine) lines.push(`engine: ${opts.engine}`);
  if (opts.mode) lines.push(`mode: ${opts.mode}`);
  const events = opts.events ?? [];
  lines.push(
    ...(events.length ? transcriptFromEvents(events) : transcriptFromItems(opts.items ?? []))
  );
  if (events.length) {
    if (lines.length) lines.push('');
    lines.push(CHAT_EXPORT_BANNER);
    for (const event of events) lines.push(JSON.stringify(event));
  }
  return lines.join('\n');
}

export const ChatArchiveInfo = z.strictObject({
  session_id: z.string(),
  path: z.string(),
  bytes: z.number(),
  modified: z.number(),
});
export type ChatArchiveInfo = z.infer<typeof ChatArchiveInfo>;

export async function fetchChatArchives(signal?: AbortSignal): Promise<ChatArchiveInfo[]> {
  const res = await fetch('/api/chat/archives', {
    signal,
    headers: { Accept: 'application/json' },
  });
  if (!res.ok) throw new ApiUnavailableError(`HTTP ${res.status}`);
  const raw: unknown = await res.json();
  const parsed = z.strictObject({ archives: z.array(ChatArchiveInfo) }).safeParse(raw);
  if (!parsed.success) throw new ApiUnavailableError('chat archives are not JSON');
  return parsed.data.archives;
}

export async function fetchChatArchive(
  sessionId: string,
  signal?: AbortSignal
): Promise<{ session_id: string; path: string; body: string }> {
  const res = await fetch(`/api/chat/archives/${encodeURIComponent(sessionId)}`, {
    signal,
    headers: { Accept: 'application/json' },
  });
  if (!res.ok) throw new ApiUnavailableError(`HTTP ${res.status}`);
  const raw: unknown = await res.json();
  const parsed = z
    .strictObject({ session_id: z.string(), path: z.string(), body: z.string() })
    .safeParse(raw);
  if (!parsed.success) throw new ApiUnavailableError('chat archive is not JSON');
  return parsed.data;
}

/** Is a path from `files_touched` safe to link into the diff view? (workspace-relative only) */
export function isWorkspacePath(p: string): boolean {
  return (
    !p.startsWith('/') &&
    !p.includes('\\') &&
    p.split('/').every(s => s !== '' && s !== '.' && s !== '..' && !s.startsWith('.'))
  );
}
