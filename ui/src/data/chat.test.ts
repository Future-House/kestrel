import { describe, expect, it } from 'vitest';
import {
  ChatCapabilities,
  ChatSessionInfo,
  chatReducer,
  formatChatExport,
  initialChatState,
  isWorkspacePath,
  type ChatState,
} from './chat';
import { ChatEvent, type ChatEvent as E } from './protocols';

let seq = 0;
const base = () => ({
  protocol: 'kestrel.chat/v1' as const,
  session_id: 's',
  seq: seq++,
  ts: '2026-01-01T00:00:00Z',
});
const ev = (e: Record<string, unknown>): E => ChatEvent.parse({ ...base(), ...e });
const run = (events: E[], from: ChatState = initialChatState) =>
  events.reduce((s, e) => chatReducer(s, { type: 'event', event: e }), from);

describe('chatReducer', () => {
  it('shows a pending message immediately and reconciles the server echo', () => {
    seq = 0;
    const pending = chatReducer(initialChatState, { type: 'send_pending', id: 'pending-0', text: 'test' });
    expect(pending.busy).toBe(true);
    expect(pending.items).toMatchObject([{ kind: 'user', text: 'test' }]);
    const confirmed = run([ev({ type: 'user_message', turn_id: 't1', text: 'test' })], pending);
    expect(confirmed.items).toHaveLength(1);
    expect(confirmed.items[0]).toMatchObject({ turnId: 't1', text: 'test' });
    expect(chatReducer(confirmed, { type: 'send_failed', id: 'pending-0' })).toEqual(confirmed);
    expect(chatReducer(pending, { type: 'send_failed', id: 'pending-0' })).toEqual(initialChatState);
  });

  it('streams deltas into one assistant message, then finalizes it', () => {
    seq = 0;
    const s = run([
      ev({ type: 'user_message', turn_id: 't1', text: 'hi' }),
      ev({ type: 'assistant_delta', turn_id: 't1', message_id: 'm1', text: 'Hel' }),
      ev({ type: 'assistant_delta', turn_id: 't1', message_id: 'm1', text: 'lo' }),
    ]);
    expect(s.busy).toBe(true);
    const a = s.items.find(i => i.kind === 'assistant');
    expect(a).toMatchObject({ text: 'Hello', streaming: true });
    const done = run(
      [
        ev({ type: 'assistant_message', turn_id: 't1', message_id: 'm1', text: 'Hello!' }),
        ev({ type: 'turn_end', turn_id: 't1', reason: 'complete' }),
      ],
      s
    );
    expect(done.busy).toBe(false);
    expect(done.items.filter(i => i.kind === 'assistant')).toHaveLength(1);
    expect(done.items.find(i => i.kind === 'assistant')).toMatchObject({
      text: 'Hello!',
      streaming: false,
    });
  });

  it('upserts tool calls by id', () => {
    seq = 0;
    const s = run([
      ev({
        type: 'tool_call',
        turn_id: 't',
        id: 'c1',
        name: 'read',
        args_summary: 'a',
        state: 'running',
        result_summary: null,
      }),
      ev({
        type: 'tool_call',
        turn_id: 't',
        id: 'c1',
        name: 'read',
        args_summary: 'a',
        state: 'done',
        result_summary: 'ok',
      }),
    ]);
    const tools = s.items.filter(i => i.kind === 'tool');
    expect(tools).toHaveLength(1);
    expect(tools[0]).toMatchObject({ call: { state: 'done', result_summary: 'ok' } });
  });

  it('tracks permission resolution and expires unanswered requests at turn end', () => {
    seq = 0;
    let s = run([
      ev({ type: 'user_message', turn_id: 't', text: 'x' }),
      ev({
        type: 'permission_request',
        turn_id: 't',
        id: 'p1',
        kind: 'write',
        summary: 'w',
        cost: null,
      }),
      ev({
        type: 'permission_request',
        turn_id: 't',
        id: 'p2',
        kind: 'network',
        summary: 'n',
        cost: null,
      }),
    ]);
    s = chatReducer(s, { type: 'permission_sent', id: 'p1', decision: 'deny' });
    s = run([ev({ type: 'turn_end', turn_id: 't', reason: 'cancelled' })], s);
    const perms = s.items.filter(i => i.kind === 'permission');
    expect(perms.map(p => p.kind === 'permission' && p.resolution)).toEqual(['denied', 'expired']);
  });

  it('an answered permission is not expired by a turn_end that arrives first', () => {
    seq = 0;
    let s = run([
      ev({
        type: 'permission_request',
        turn_id: 't',
        id: 'p1',
        kind: 'write',
        summary: 'w',
        cost: null,
      }),
    ]);
    s = chatReducer(s, { type: 'permission_sent', id: 'p1', decision: 'allow' }); // optimistic
    s = run([ev({ type: 'turn_end', turn_id: 't', reason: 'complete' })], s);
    expect(s.items.find(i => i.kind === 'permission')).toMatchObject({ resolution: 'allowed' });
    // a failed delivery reopens the request
    let t = run([
      ev({
        type: 'permission_request',
        turn_id: 'u',
        id: 'p2',
        kind: 'run',
        summary: 'r',
        cost: null,
      }),
    ]);
    t = chatReducer(t, { type: 'permission_sent', id: 'p2', decision: 'deny' });
    t = chatReducer(t, { type: 'permission_failed', id: 'p2' });
    expect(t.items.find(i => i.kind === 'permission')).toMatchObject({ resolution: 'pending' });
  });

  it('ignores replayed events (reconnect) by seq', () => {
    seq = 0;
    const first = ev({ type: 'user_message', turn_id: 't', text: 'x' });
    const s = run([first, first]);
    expect(s.items).toHaveLength(1);
  });

  it('records errors and files touched', () => {
    seq = 0;
    const s = run([
      ev({ type: 'files_touched', turn_id: 't', paths: ['suites/a/x.yaml'] }),
      ev({ type: 'error', turn_id: null, code: 'boom', message: 'failed', recoverable: false }),
    ]);
    expect(s.items.map(i => i.kind)).toEqual(['files', 'error']);
  });
});

describe('ChatEvent schema', () => {
  it('rejects off-protocol events (e.g. a scientific approval)', () => {
    seq = 0;
    expect(ChatEvent.safeParse({ ...base(), type: 'variant_approved', turn_id: 't' }).success).toBe(
      false
    );
    expect(
      ChatEvent.safeParse({
        ...base(),
        type: 'turn_end',
        turn_id: 't',
        reason: 'complete',
        extra: 1,
      }).success
    ).toBe(false);
  });
});

describe('ChatCapabilities limits', () => {
  const baseCaps = {
    engine: 'replay' as const,
    live_allowed: false,
    scenarios: [] as string[],
    budget_notice: null,
  };
  it('accepts engine ldp when the server advertises it', () => {
    const limits = { max_turns: 20, max_session_minutes: 30, max_cost_usd: 2 };
    expect(
      ChatCapabilities.parse({
        ...baseCaps,
        engine: 'ldp',
        live_allowed: true,
        budget_notice: 'billed by the LMI provider',
        limits,
      }).engine
    ).toBe('ldp');
    expect(
      ChatSessionInfo.parse({
        session_id: 's',
        engine: 'ldp',
        mode: 'design',
        live: true,
        mode_label: 'Design mode',
        scenarios: [],
        limits,
      }).engine
    ).toBe('ldp');
  });

  it('requires max_cost_usd on limits', () => {
    const limits = { max_turns: 20, max_session_minutes: 30, max_cost_usd: 2 };
    expect(ChatCapabilities.parse({ ...baseCaps, limits }).limits.max_cost_usd).toBe(2);
    expect(
      ChatCapabilities.safeParse({
        ...baseCaps,
        limits: { max_turns: 20, max_session_minutes: 30 },
      }).success
    ).toBe(false);
  });
});

describe('formatChatExport', () => {
  it('writes a readable transcript and optional protocol events', () => {
    const text = formatChatExport({
      sessionId: 's-1',
      engine: 'replay',
      mode: 'design',
      events: [
        { type: 'user_message', text: 'hello' },
        { type: 'assistant_delta', message_id: 'm1', text: 'Hel' },
        { type: 'assistant_message', message_id: 'm1', text: 'Hello!' },
        { type: 'turn_end', reason: 'complete' },
      ],
    });
    expect(text).toContain('session_id: s-1');
    expect(text).toContain('engine: replay');
    expect(text).toContain('You: hello');
    expect(text).toContain('Assistant: Hello!');
    expect(text).toContain('Turn end: complete');
    expect(text).toContain('--- kestrel.chat/v1 ---');
    expect(text).toContain('"type":"user_message"');
  });
});

describe('isWorkspacePath', () => {
  it('only links safe workspace-relative paths', () => {
    expect(isWorkspacePath('suites/a/cases/x.yaml')).toBe(true);
    for (const bad of [
      '/etc/passwd',
      '../x',
      'suites/../x',
      '.kestrel/a',
      'a\\b',
      'a//b',
      'runs/./x',
    ]) {
      expect(isWorkspacePath(bad), bad).toBe(false);
    }
  });
});
