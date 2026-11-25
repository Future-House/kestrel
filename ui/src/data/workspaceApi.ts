/** Client for the workspace endpoints. Writes carry the per-process CSRF token. */
import { ApiErrorBody } from './schemas';
import { ApiUnavailableError, NotFoundError } from './api';
import { ApiEvent, type ApiEvent as ApiEventT } from './protocols';
import {
  Baseline,
  ConflictBody,
  DocView,
  ForbiddenBody,
  HistoryObject,
  InvalidBody,
  Session,
  ValidateResult,
  VariantSetView,
  WorkspaceOverview,
  type Baseline as BaselineT,
  type DocView as DocViewT,
  type Session as SessionT,
  type VariantSetView as VariantSetViewT,
  type WorkspaceOverview as WorkspaceOverviewT,
} from './workspaceSchemas';
import { DriftError, parseWithDrift } from './validate';

/** The file changed since the user loaded it (HTTP 409). Never overwritten; show the diff. */
export class ConflictError extends Error {
  readonly kind = 'conflict' as const;
  constructor(
    readonly detail: string,
    readonly code: 'conflict' | 'unreviewed_changes',
    readonly path: string | null,
    readonly expectedSha: string | null,
    readonly currentSha: string | null,
    readonly ids: string[]
  ) {
    super(detail);
    this.name = 'ConflictError';
  }
}

/** Backend validation rejected the request (HTTP 422); every issue is listed. */
export class InvalidError extends Error {
  readonly kind = 'invalid' as const;
  constructor(
    readonly errors: string[],
    detail?: string
  ) {
    super(detail ?? 'validation failed');
    this.name = 'InvalidError';
  }
}

/** A backend guard refused the action (HTTP 403): no actor, agent session, bad token/origin. */
export class RefusedError extends Error {
  readonly kind = 'refused' as const;
  constructor(
    readonly code: 'actor_not_configured' | 'agent_session_refused' | 'bad_token' | 'bad_origin',
    readonly detail: string
  ) {
    super(detail);
    this.name = 'RefusedError';
  }
}

export class WritesDisabledError extends Error {
  readonly kind = 'writes_disabled' as const;
  constructor() {
    super('The server is read-only. Restart it with --allow-writes to enable panel actions.');
    this.name = 'WritesDisabledError';
  }
}

const q = encodeURIComponent;

async function raise(res: Response, what: string): Promise<never> {
  let raw: unknown;
  try {
    raw = await res.json();
  } catch {
    raw = undefined;
  }
  if (res.status === 404) throw new NotFoundError(what);
  if (res.status === 405 && (raw as { error?: string } | undefined)?.error === 'writes_disabled') {
    throw new WritesDisabledError();
  }
  if (res.status === 409) {
    const b = ConflictBody.safeParse(raw);
    if (b.success) {
      throw new ConflictError(
        b.data.detail,
        b.data.error,
        b.data.path ?? null,
        b.data.expected_sha256 ?? null,
        b.data.current_sha256 ?? null,
        b.data.ids ?? []
      );
    }
  }
  if (res.status === 422) {
    const b = InvalidBody.safeParse(raw);
    if (b.success) throw new InvalidError(b.data.errors, b.data.detail);
    const d = ApiErrorBody.safeParse(raw);
    if (d.success && d.data.error === 'schema_validation_failed') {
      throw new DriftError(what, d.data.errors ?? [], {
        file: d.data.file,
        foundVersion: d.data.schema_version ?? null,
        detectedBy: 'api',
      });
    }
  }
  if (res.status === 403) {
    const b = ForbiddenBody.safeParse(raw);
    if (b.success) throw new RefusedError(b.data.error, b.data.detail);
  }
  const d = ApiErrorBody.safeParse(raw);
  throw new ApiUnavailableError(`HTTP ${res.status}${d.success ? `: ${d.data.detail ?? d.data.error}` : ''}`);
}

async function request(
  path: string,
  what: string,
  init: RequestInit & { signal?: AbortSignal }
): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(path, init);
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') throw err;
    throw new ApiUnavailableError(err instanceof Error ? err.message : String(err));
  }
  if (!res.ok) return raise(res, what);
  return res;
}

async function json(res: Response, what: string): Promise<unknown> {
  try {
    return await res.json();
  } catch {
    throw new DriftError(what, ['response is not JSON'], { detectedBy: 'ui' });
  }
}

const get = async (path: string, what: string, signal?: AbortSignal) =>
  json(await request(path, what, { signal, headers: { Accept: 'application/json' } }), what);

// ---------------------------------------------------------------- session / token
let cachedSession: Promise<SessionT> | null = null;

export function fetchSession(signal?: AbortSignal): Promise<SessionT> {
  cachedSession ??= get('/api/session', 'session', signal).then(
    raw => parseWithDrift(Session, raw, { what: 'session' }).value,
    err => {
      cachedSession = null;
      throw err;
    }
  );
  return cachedSession;
}
export function resetSessionCache(): void {
  cachedSession = null;
}

export async function postResponse(path: string, what: string, body: unknown): Promise<Response> {
  const { csrf_token } = await fetchSession();
  return request(path, what, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
      'X-Kestrel-Token': csrf_token,
    },
    body: JSON.stringify(body),
  });
}

export async function post(path: string, what: string, body: unknown): Promise<unknown> {
  return json(await postResponse(path, what, body), what);
}

// ---------------------------------------------------------------- reads
export async function fetchWorkspace(signal?: AbortSignal): Promise<WorkspaceOverviewT> {
  return parseWithDrift(WorkspaceOverview, await get('/api/workspace', 'workspace', signal), {
    what: 'workspace overview',
  }).value;
}

export async function fetchDoc(path: string, signal?: AbortSignal): Promise<DocViewT> {
  const what = `file ${path}`;
  return parseWithDrift(DocView, await get(`/api/workspace/doc?path=${q(path)}`, what, signal), {
    what,
    file: path,
  }).value;
}

export async function fetchVariantSet(
  path: string,
  view: 'full' | 'design' = 'full',
  signal?: AbortSignal
): Promise<VariantSetViewT> {
  const what = `variant set ${path}`;
  const raw = await get(`/api/workspace/variants?path=${q(path)}&view=${view}`, what, signal);
  return parseWithDrift(VariantSetView, raw, { what, file: path }).value;
}

export async function fetchBaseline(
  path: string,
  label: 'seen' | 'approved',
  signal?: AbortSignal
): Promise<BaselineT> {
  const what = `${label} baseline of ${path}`;
  const raw = await get(
    `/api/workspace/history/baseline?path=${q(path)}&label=${label}`,
    what,
    signal
  );
  return parseWithDrift(Baseline, raw, { what }).value;
}

export async function fetchSnapshotText(
  path: string,
  sha256: string,
  signal?: AbortSignal
): Promise<string> {
  const what = `saved version of ${path}`;
  const raw = await get(
    `/api/workspace/history/object?path=${q(path)}&sha256=${q(sha256)}`,
    what,
    signal
  );
  return parseWithDrift(HistoryObject, raw, { what }).value.text;
}

// ---------------------------------------------------------------- writes
export async function markSeen(path: string, sha256: string): Promise<void> {
  await post('/api/workspace/history/seen', 'mark seen', { path, sha256 });
}

export async function validateText(kind: string, text: string) {
  const raw = await post('/api/workspace/validate', 'validation', { kind, text });
  return parseWithDrift(ValidateResult, raw, { what: 'validation result' }).value;
}

async function variantWrite(endpoint: string, body: Record<string, unknown>, path: string) {
  const what = `variant set ${path}`;
  const raw = await post(`/api/workspace/variants/${endpoint}`, what, body);
  return parseWithDrift(VariantSetView, raw, { what, file: path }).value;
}

export const proposeVariants = async (suite: string): Promise<VariantSetViewT> => {
  const raw = await post('/api/workspace/variants/propose', 'propose variants', { suite });
  return parseWithDrift(VariantSetView, raw, { what: 'proposed variant set' }).value;
};
export const editVariant = (
  path: string,
  expected: string,
  id: string,
  changes: Record<string, unknown>
) => variantWrite('edit', { path, expected_sha256: expected, id, changes }, path);
export const approveVariants = (path: string, expected: string, ids: string[]) =>
  variantWrite('approve', { path, expected_sha256: expected, ids }, path);
export const rejectVariants = (path: string, expected: string, ids: string[]) =>
  variantWrite('reject', { path, expected_sha256: expected, ids }, path);
export const reviewVariants = (path: string, expected: string) =>
  variantWrite('review', { path, expected_sha256: expected }, path);

// ---------------------------------------------------------------- events (SSE)
/** Subscribe to `/api/events`. Off-protocol messages are dropped (and reported), never trusted. */
export function subscribeEvents(
  onEvent: (e: ApiEventT) => void,
  onProblem?: (msg: string) => void
): () => void {
  if (typeof EventSource === 'undefined') return () => {};
  const es = new EventSource('/api/events');
  es.onmessage = m => {
    try {
      const parsed = ApiEvent.safeParse(JSON.parse(String(m.data)));
      if (parsed.success) onEvent(parsed.data);
      else onProblem?.(`unrecognized event: ${parsed.error.issues[0]?.message ?? 'invalid'}`);
    } catch {
      onProblem?.('event was not JSON');
    }
  };
  es.onerror = () => onProblem?.('event stream interrupted; retrying');
  return () => es.close();
}
