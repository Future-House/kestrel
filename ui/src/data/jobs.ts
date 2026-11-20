/** Run launcher + jobs: pre-flight, launch, status, log tail, cancel (offline runs only). */
import { z } from 'zod';
import { ApiUnavailableError, NotFoundError } from './api';
import { JobState } from './protocols';
import { Provenance } from './schemas';
import { parseWithDrift } from './validate';
import { post } from './workspaceApi';

const str = z.string();
const nstr = z.string().nullable();

export const PreflightDesigner = z.strictObject({
  name: str,
  known: z.boolean(),
  offline: z.boolean(),
  launchable: z.boolean(),
  available: z.boolean(),
  reason: str,
  requires_network: z.boolean(),
  requires_paid_api: z.boolean(),
  unsupported_cases: z.array(z.strictObject({ case_id: str, reason: str })),
});
export const PreflightPrereg = z.strictObject({
  path: str,
  study_id: nstr,
  status: z.enum(['draft', 'locked', 'invalid']),
  matches_suite: z.boolean().nullable().optional(),
  problems: z.array(str),
});
export const Preflight = z.strictObject({
  suite: str,
  provenance: Provenance,
  n_cases: z.number().int(),
  variants_file: nstr,
  designers: z.array(PreflightDesigner),
  preregistrations: z.array(PreflightPrereg),
  paid_note: str,
});
export const Job = z.strictObject({
  schema_version: z.literal('kestrel.job_status/v1'),
  run_id: str,
  state: JobState,
  suite: str,
  designers: z.array(str),
  split: str,
  prereg: nstr,
  pid: z.number().int().nullable(),
  created: str,
  started: nstr,
  finished: nstr,
  exit_code: z.number().int().nullable(),
  log: str,
  command: z.array(str),
  error: nstr,
});
export const JobLog = z.strictObject({
  run_id: str,
  text: str,
  size: z.number().int(),
  truncated: z.boolean(),
});

export type Preflight = z.infer<typeof Preflight>;
export type Job = z.infer<typeof Job>;
export type JobLog = z.infer<typeof JobLog>;

const q = encodeURIComponent;

async function get(path: string, what: string, signal?: AbortSignal): Promise<unknown> {
  let res: Response;
  try {
    res = await fetch(path, { signal, headers: { Accept: 'application/json' } });
  } catch (e) {
    if (e instanceof DOMException && e.name === 'AbortError') throw e;
    throw new ApiUnavailableError(e instanceof Error ? e.message : String(e));
  }
  if (res.status === 404) throw new NotFoundError(what);
  if (!res.ok) throw new ApiUnavailableError(`HTTP ${res.status}`);
  return res.json();
}

export async function fetchPreflight(suite: string, signal?: AbortSignal): Promise<Preflight> {
  const what = `pre-flight for ${suite}`;
  return parseWithDrift(
    Preflight,
    await get(`/api/workspace/preflight?suite=${q(suite)}`, what, signal),
    {
      what,
    }
  ).value;
}

export async function fetchJob(runId: string, signal?: AbortSignal): Promise<Job> {
  const what = `job ${runId}`;
  return parseWithDrift(Job, await get(`/api/workspace/jobs/${q(runId)}`, what, signal), { what })
    .value;
}

export async function fetchJobLog(runId: string, signal?: AbortSignal): Promise<JobLog> {
  const what = `log of ${runId}`;
  return parseWithDrift(JobLog, await get(`/api/workspace/jobs/${q(runId)}/log`, what, signal), {
    what,
  }).value;
}

export async function launchJob(body: {
  suite: string;
  designers: string[];
  split: 'all' | 'dev' | 'heldout';
  runId?: string;
  prereg?: string;
}): Promise<Job> {
  const raw = await post('/api/workspace/jobs', 'launch', {
    suite: body.suite,
    designers: body.designers,
    split: body.split,
    run_id: body.runId ?? null,
    prereg: body.prereg ?? null,
  });
  return parseWithDrift(Job, raw, { what: 'job' }).value;
}

export async function cancelJob(runId: string): Promise<Job> {
  const raw = await post(`/api/workspace/jobs/${q(runId)}/cancel`, 'cancel', {});
  return parseWithDrift(Job, raw, { what: 'job' }).value;
}
