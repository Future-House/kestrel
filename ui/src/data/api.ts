/** Client for the local read-only Kestrel API (`python -m kestrel.api`). Same-origin only. */
import {
  ApiErrorBody,
  Artifact,
  ARTIFACT_SCHEMA_VERSIONS,
  ArtifactResponse,
  Health,
  Run,
  RUN_SCHEMA_VERSIONS,
  RunResponse,
  RunsResponse,
  type Artifact as ArtifactT,
  type Health as HealthT,
  type Run as RunT,
  type RunSummary,
} from './schemas';
import { RunCatalog, RunReview, TrajectoryHistory } from './runReview';
import { BenchUsage, HarvestUsage, UsageIndex } from './usage';
import { DriftError, parseWithDrift, type Parsed } from './validate';

export class NotFoundError extends Error {
  readonly kind = 'not_found' as const;
  constructor(readonly what: string) {
    super(`${what} not found`);
    this.name = 'NotFoundError';
  }
}

export class ApiUnavailableError extends Error {
  readonly kind = 'unavailable' as const;
  constructor(readonly detail: string) {
    super('Kestrel API unreachable');
    this.name = 'ApiUnavailableError';
  }
}

export type LoadError = DriftError | NotFoundError | ApiUnavailableError;

const seg = (s: string) => encodeURIComponent(s);

async function request(path: string, what: string, signal?: AbortSignal): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(path, { signal, headers: { Accept: 'application/json, text/markdown' } });
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') throw err;
    throw new ApiUnavailableError(err instanceof Error ? err.message : String(err));
  }
  if (res.ok) return res;
  let body: ApiErrorBody | undefined;
  try {
    const parsed = ApiErrorBody.safeParse(await res.json());
    body = parsed.success ? parsed.data : undefined;
  } catch {
    body = undefined;
  }
  if (res.status === 404) throw new NotFoundError(what);
  if (res.status === 422 && body?.error === 'schema_validation_failed') {
    throw new DriftError(what, body.errors ?? [], {
      file: body.file,
      foundVersion: body.schema_version ?? null,
      detectedBy: 'api',
    });
  }
  throw new ApiUnavailableError(`HTTP ${res.status}${body ? `: ${body.error}` : ''}`);
}

export async function getJson(path: string, what: string, signal?: AbortSignal): Promise<unknown> {
  const res = await request(path, what, signal);
  try {
    return await res.json();
  } catch {
    throw new DriftError(what, ['response is not JSON'], { detectedBy: 'ui' });
  }
}

export async function fetchHealth(signal?: AbortSignal): Promise<HealthT> {
  return parseWithDrift(Health, await getJson('/api/health', 'API health', signal), {
    what: 'API health',
  }).value;
}

export async function fetchRuns(
  signal?: AbortSignal,
  catalog = false
): Promise<Parsed<RunSummary[]>> {
  const env = parseWithDrift(
    RunsResponse,
    await getJson(catalog ? '/api/runs?catalog=true' : '/api/runs', 'runs list', signal),
    {
      what: 'runs list',
    }
  );
  return { value: env.value.runs, unknownFields: env.unknownFields };
}

export async function fetchRunCatalog(signal?: AbortSignal) {
  const what = 'run catalog';
  return parseWithDrift(RunCatalog, await getJson('/api/run-catalog', what, signal), { what }).value
    .runs;
}

export async function fetchRunReview(runId: string, signal?: AbortSignal): Promise<RunReview> {
  const what = 'run review';
  return parseWithDrift(RunReview, await getJson(`/api/runs/${seg(runId)}/review`, what, signal), {
    what,
  }).value;
}

export async function fetchTrajectoryHistory(
  runId: string,
  trajectoryId: string,
  offset: number,
  signal?: AbortSignal
) {
  const what = 'trajectory history';
  const url = `/api/runs/${seg(runId)}/trajectory-history/${seg(trajectoryId)}?offset=${offset}`;
  return parseWithDrift(TrajectoryHistory, await getJson(url, what, signal), { what }).value;
}

export interface LoadedRun extends Parsed<RunT> {
  path: string;
}

export async function fetchRun(runId: string, signal?: AbortSignal): Promise<LoadedRun> {
  const what = `run ${runId}`;
  const env = parseWithDrift(RunResponse, await getJson(`/api/runs/${seg(runId)}`, what, signal), {
    what,
  }).value;
  const run = parseWithDrift(Run, env.run, {
    what: 'run.json',
    file: env.path,
    expectedVersions: RUN_SCHEMA_VERSIONS,
  });
  return { ...run, path: env.path };
}

export interface LoadedArtifact extends Parsed<ArtifactT> {
  path: string;
  semanticErrors: string[];
}

export async function fetchArtifact(
  runId: string,
  caseId: string,
  designer: string,
  signal?: AbortSignal
): Promise<LoadedArtifact> {
  const what = `artifact ${caseId}/${designer}`;
  const env = parseWithDrift(
    ArtifactResponse,
    await getJson(
      `/api/runs/${seg(runId)}/artifacts/${seg(caseId)}/${seg(designer)}`,
      what,
      signal
    ),
    { what }
  ).value;
  const art = parseWithDrift(Artifact, env.artifact, {
    what: 'evaluation artifact',
    file: env.path,
    expectedVersions: ARTIFACT_SCHEMA_VERSIONS,
  });
  return { ...art, path: env.path, semanticErrors: env.semantic_errors };
}

export async function fetchUsage(signal?: AbortSignal): Promise<UsageIndex> {
  const what = 'local usage index';
  return parseWithDrift(UsageIndex, await getJson('/api/usage', what, signal), { what }).value;
}

export async function fetchHarvestUsage(key: string, signal?: AbortSignal): Promise<HarvestUsage> {
  const what = 'harvest usage';
  return parseWithDrift(
    HarvestUsage,
    await getJson(`/api/usage/harvest?key=${seg(key)}`, what, signal),
    { what }
  ).value;
}

export async function fetchBenchUsage(runId: string, signal?: AbortSignal): Promise<BenchUsage> {
  const what = 'benchmark usage';
  return parseWithDrift(BenchUsage, await getJson(`/api/usage/bench/${seg(runId)}`, what, signal), {
    what,
  }).value;
}

export async function fetchReport(runId: string, signal?: AbortSignal): Promise<string> {
  const res = await request(`/api/runs/${seg(runId)}/report`, `report for ${runId}`, signal);
  return res.text();
}
