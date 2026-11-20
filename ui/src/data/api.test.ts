import { afterEach, describe, expect, it, vi } from 'vitest';
import { rawArtifact, rawRun } from '@/test/fixtures';
import { ApiUnavailableError, fetchArtifact, fetchRun, fetchRuns, NotFoundError } from './api';
import { DriftError } from './validate';

function mockFetch(status: number, body: unknown) {
  const fn = vi.fn<(input: RequestInfo | URL) => Promise<Response>>(
    async () => new Response(typeof body === 'string' ? body : JSON.stringify(body), { status })
  );
  vi.stubGlobal('fetch', fn);
  return fn;
}

afterEach(() => vi.unstubAllGlobals());

describe('api client', () => {
  it('parses a run envelope and validates run.json', async () => {
    mockFetch(200, { api_version: 'kestrel.api/v1', path: 'r/run.json', run: rawRun() });
    const run = await fetchRun('r');
    expect(run.path).toBe('r/run.json');
    expect(run.value.run_id).toBe('fixture-run');
  });

  it('encodes path segments', async () => {
    const fn = mockFetch(200, {
      api_version: 'kestrel.api/v1',
      path: 'p',
      artifact: rawArtifact(),
      semantic_errors: ['x'],
    });
    const art = await fetchArtifact('r', 'a/../b', 'd');
    expect(String(fn.mock.calls[0]![0])).toBe('/api/runs/r/artifacts/a%2F..%2Fb/d');
    expect(art.semanticErrors).toEqual(['x']);
  });

  it('maps 404 to NotFoundError', async () => {
    mockFetch(404, { error: 'not_found' });
    await expect(fetchRun('nope')).rejects.toBeInstanceOf(NotFoundError);
  });

  it('maps backend 422 to a DriftError detected by the API', async () => {
    mockFetch(422, {
      error: 'schema_validation_failed',
      file: 'r/run.json',
      schema_version: 'kestrel.bench_run/v1',
      errors: ['suite: Field required'],
    });
    const err = await fetchRun('r').catch((e: unknown) => e);
    expect(err).toBeInstanceOf(DriftError);
    expect((err as DriftError).opts).toMatchObject({ detectedBy: 'api', file: 'r/run.json' });
  });

  it('reports UI-side drift inside a valid envelope', async () => {
    const run = rawRun();
    delete run.outcomes;
    mockFetch(200, { api_version: 'kestrel.api/v1', path: 'r/run.json', run });
    await expect(fetchRun('r')).rejects.toBeInstanceOf(DriftError);
  });

  it('rejects an unknown API version', async () => {
    mockFetch(200, { api_version: 'kestrel.api/v9', runs: [] });
    await expect(fetchRuns()).rejects.toBeInstanceOf(DriftError);
  });

  it('maps network failure to ApiUnavailableError', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => Promise.reject(new TypeError('Failed to fetch')))
    );
    await expect(fetchRuns()).rejects.toBeInstanceOf(ApiUnavailableError);
  });
});
