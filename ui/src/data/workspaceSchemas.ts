/**
 * Workspace API payloads (`/api/session`, `/api/workspace/*`). Strict, like the rest of this
 * layer: a backend change surfaces as a drift panel, never a blank screen.
 * Parity with the backend for AgentSpec and VariantSet is tested against JSON Schema snapshots.
 */
import { z } from 'zod';
import { Direction, ManualIntervention, Provenance, Variant, VariantKind } from './schemas';

const str = z.string();
const nstr = z.string().nullable();
const jsonRecord = z.record(z.string(), z.unknown());

export const ChatInfo = z.looseObject({
  engine: nstr,
  live_allowed: z.boolean(),
});
export const Session = z.looseObject({
  api_version: str,
  csrf_token: str,
  writes_allowed: z.boolean(),
  workspace: nstr,
  actor: nstr,
  actor_help: nstr,
  chat: ChatInfo,
});

export const Snapshot = z.strictObject({
  ts: str,
  path: str,
  sha256: str,
  by: str,
  label: nstr,
});

export const WsCase = z.strictObject({
  case_id: str,
  split: z.enum(['dev', 'heldout']),
  area: str,
  domain: str,
  path: str,
});
export const WsSuite = z.strictObject({
  dir: str,
  error: nstr,
  suite_id: nstr,
  version: nstr,
  provenance: Provenance.nullable(),
  description: str,
  cases: z.array(WsCase),
  variant_sets: z.array(str),
  agent_spec: nstr,
});
export const WorkspaceOverview = z.strictObject({
  name: str,
  schema_version: str,
  created: str,
  suites: z.array(WsSuite),
  runs: z.number().int(),
  recent_changes: z.array(Snapshot),
});

// ---------------------------------------------------------------- variant set (the file the scientist edits)
export const VariantSetFile = z.strictObject({
  schema_version: str,
  agent: str,
  agent_spec_hash: nstr,
  proposed_by: str,
  created: str,
  notes: str,
  variants: z.array(Variant),
});
export const VariantSetView = z.strictObject({
  path: str,
  sha256: str,
  variant_set: VariantSetFile,
  log: z.array(ManualIntervention),
  pending_unlogged: z.array(str),
  allowed_directions: z.record(VariantKind, z.array(Direction)),
  view: z.enum(['full', 'design']),
  heldout_hidden_from_designers: z.boolean(),
  n_heldout: z.number().int(),
  actor: nstr,
  writes_allowed: z.boolean(),
});

// ---------------------------------------------------------------- documents
export const DocKind = z.enum([
  'suite',
  'request',
  'agent_spec',
  'variant_set',
  'profile',
  'prereg',
  'other',
]);
export const DocView = z.strictObject({
  path: str,
  sha256: str,
  kind: DocKind,
  text: str,
  parsed: z.unknown(),
  validation: z.strictObject({ ok: z.boolean(), errors: z.array(str) }),
  previous: Snapshot.nullable(),
});
export const Baseline = z.strictObject({
  path: str,
  label: z.enum(['seen', 'approved']),
  snapshot: Snapshot.nullable(),
  text: nstr,
});
export const HistoryEntries = z.strictObject({ path: str, entries: z.array(Snapshot) });
export const HistoryObject = z.strictObject({ path: str, sha256: str, text: str });
export const ValidateResult = z.strictObject({
  kind: str,
  ok: z.boolean(),
  errors: z.array(str),
});

// ---------------------------------------------------------------- AgentSpec (file shape)
export const ComponentKind = z.enum([
  'skill',
  'tool',
  'prompt_file',
  'subagent',
  'phase',
  'model',
  'other',
]);
export const AgentComponent = z.strictObject({
  id: str,
  kind: ComponentKind,
  description: str,
  path: nstr,
  supports: z.array(str),
  enabled: z.boolean(),
  removable: z.boolean(),
});
export const AdapterHandle = z.strictObject({ kind: str, ref: str, kwargs: jsonRecord });
export const AgentSpec = z.strictObject({
  name: str,
  version: str,
  summary: str,
  framework: str,
  io_contract: str,
  components: z.array(AgentComponent),
  claimed_capabilities: z.array(str),
  adapter: AdapterHandle.nullable(),
});

/** Headline of a DesignRequest; the full validated file is in the doc's text. */
export const RequestHeadline = z.looseObject({
  case_id: str,
  split: z.enum(['dev', 'heldout']),
  domain: str,
  area: str,
  intent: str,
  provenance: z.looseObject({ kind: Provenance, author: str, created: str }),
  required_capabilities: z.array(
    z.looseObject({ id: str, description: str, construct_kind: str, tags: z.array(str) })
  ),
  constraints: z.array(str),
  acceptance_criteria: z.array(
    z.looseObject({ id: str, description: str, source: str, check: z.unknown().nullable() })
  ),
  agent_spec: z.unknown().nullable(),
});

// ---------------------------------------------------------------- error bodies
export const ConflictBody = z.looseObject({
  error: z.enum(['conflict', 'unreviewed_changes']),
  detail: str,
  path: str.optional(),
  expected_sha256: str.optional(),
  current_sha256: str.optional(),
  ids: z.array(str).optional(),
});
export const InvalidBody = z.looseObject({
  error: z.literal('validation_failed'),
  detail: str.optional(),
  errors: z.array(str),
});
export const ForbiddenBody = z.looseObject({
  error: z.enum(['actor_not_configured', 'agent_session_refused', 'bad_token', 'bad_origin']),
  detail: str,
});

export type Session = z.infer<typeof Session>;
export type Snapshot = z.infer<typeof Snapshot>;
export type WsSuite = z.infer<typeof WsSuite>;
export type WorkspaceOverview = z.infer<typeof WorkspaceOverview>;
export type VariantSetView = z.infer<typeof VariantSetView>;
export type DocView = z.infer<typeof DocView>;
export type DocKind = z.infer<typeof DocKind>;
export type Baseline = z.infer<typeof Baseline>;
export type AgentSpec = z.infer<typeof AgentSpec>;
export type RequestHeadline = z.infer<typeof RequestHeadline>;
