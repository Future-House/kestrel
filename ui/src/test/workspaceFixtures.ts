/** Fixtures for workspace/chat tests, derived from the backend's recorded replay JSONL. */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import {
  ChatEvent,
  Session,
  VariantSetView,
  type ChatEvent as ChatEventT,
  type Session as SessionT,
  type VariantSetView as ViewT,
} from '@/data';

const FIXTURES = join(import.meta.dirname, '../../../src/kestrel/api/chat/fixtures');

export const SCENARIOS = [
  'normal_turn',
  'permission_request',
  'denied_permission',
  'error',
  'cancel',
] as const;

/**
 * Play a recorded scenario the way the backend's ReplayEngine does for one branch
 * (`allow` | `deny` | `cancelled` | null): same `_when` / control-line rules, same id prefixing.
 * Every event is parsed with the UI's zod protocol schema, so a fixture or schema drift fails here.
 */
export function replayEvents(
  scenario: (typeof SCENARIOS)[number],
  opts: { branch?: 'allow' | 'deny' | 'cancelled' | null; text?: string } = {}
): ChatEventT[] {
  const branch = opts.branch ?? null;
  const lines = readFileSync(join(FIXTURES, `${scenario}.jsonl`), 'utf8')
    .split('\n')
    .filter(l => l.trim() && !l.trim().startsWith('#'))
    .map(l => JSON.parse(l) as Record<string, unknown>);
  const turn = 't1';
  let seq = 0;
  const stamp = (e: Record<string, unknown>): ChatEventT =>
    ChatEvent.parse({
      protocol: 'kestrel.chat/v1',
      session_id: 's-test',
      seq: seq++,
      ts: '2026-01-01T00:00:00Z',
      ...e,
    });
  const out: ChatEventT[] = [
    stamp({ type: 'user_message', turn_id: turn, text: opts.text ?? 'hello' }),
  ];
  let waitedForBranch = false;
  for (const line of lines) {
    if (line._control) {
      if (branch !== null) waitedForBranch = true;
      continue;
    }
    const when = line._when as string | undefined;
    if (when !== undefined && when !== branch) continue;
    if (when === undefined && branch === 'cancelled' && waitedForBranch) continue;
    const ev: Record<string, unknown> = Object.fromEntries(
      Object.entries(line).filter(([k]) => !k.startsWith('_'))
    );
    if (ev.turn_id === '$turn') ev.turn_id = turn;
    for (const k of ['id', 'message_id']) {
      if (typeof ev[k] === 'string') ev[k] = `${turn}-${ev[k] as string}`;
    }
    out.push(stamp(ev));
  }
  return out;
}

export function session(over: Partial<SessionT> = {}): SessionT {
  return Session.parse({
    api_version: 'kestrel.api/v1',
    csrf_token: 'tok',
    writes_allowed: true,
    workspace: 'ws',
    actor: 'expert:tester',
    actor_help: null,
    chat: { engine: 'replay', live_allowed: false },
    ...over,
  });
}

const variant = (id: string, over: Record<string, unknown> = {}) => ({
  id,
  kind: 'ablated',
  description: `Remove ${id}`,
  operation: { action: 'remove_component', component_id: id, ref: null, params: {} },
  expected_effect: { capability: 'cap_a', direction: 'degrade' },
  split: 'dev',
  targets: ['cap_a'],
  rationale: '',
  source: 'test',
  status: 'proposed',
  approved_by: null,
  proposal_hash: 'v-1',
  ...over,
});

export function variantView(over: Record<string, unknown> = {}): ViewT {
  return VariantSetView.parse({
    path: 'suites/bench/variants/a.variants.yaml',
    sha256: 'sha256:aaa',
    variant_set: {
      schema_version: 'kestrel.variant_set/v1',
      agent: 'toy',
      agent_spec_hash: null,
      proposed_by: 'test',
      created: '2026-01-01',
      notes: '',
      variants: [
        variant('v-dev'),
        variant('v-held', { split: 'heldout' }),
        variant('v-ok', { status: 'approved', approved_by: 'expert:x' }),
      ],
    },
    log: [
      {
        timestamp: '2026-01-02T00:00:00+00:00',
        actor: 'expert:x',
        action: 'approve_variant',
        target: 'v-ok',
        details: { status: 'approved' },
      },
    ],
    pending_unlogged: [],
    allowed_directions: {
      mutated: ['degrade'],
      ablated: ['degrade', 'improve', 'none'],
      improved: ['improve'],
      neutral: ['none'],
    },
    view: 'full',
    heldout_hidden_from_designers: true,
    n_heldout: 1,
    actor: 'expert:tester',
    writes_allowed: true,
    ...over,
  });
}
