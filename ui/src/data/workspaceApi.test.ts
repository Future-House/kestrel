import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  ConflictError,
  fetchVariantSet,
  InvalidError,
  RefusedError,
  rejectVariants,
  resetSessionCache,
  WritesDisabledError,
} from './workspaceApi';
import { DriftError } from './validate';

const session = {
  api_version: 'kestrel.api/v1',
  csrf_token: 'tok',
  writes_allowed: true,
  workspace: 'w',
  actor: 'expert:a',
  actor_help: null,
  chat: { engine: null, live_allowed: false },
};
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

function mockFetch(handler: (url: string, init?: RequestInit) => Response) {
  const f = vi.fn(async (url: string | URL | Request, init?: RequestInit) =>
    String(url) === '/api/session' ? json(session) : handler(String(url), init)
  );
  vi.stubGlobal('fetch', f);
  return f;
}

afterEach(() => {
  vi.unstubAllGlobals();
  resetSessionCache();
});

describe('write errors', () => {
  it('sends the CSRF token and JSON, and maps 409 to ConflictError', async () => {
    const f = mockFetch(() =>
      json(
        {
          error: 'conflict',
          detail: 'changed',
          path: 'p',
          expected_sha256: 'a',
          current_sha256: 'b',
        },
        409
      )
    );
    await expect(rejectVariants('suites/x/v.yaml', 'a', ['v1'])).rejects.toMatchObject({
      kind: 'conflict',
      currentSha: 'b',
      expectedSha: 'a',
    });
    const call = f.mock.calls.find(c => String(c[0]).includes('/reject'))!;
    const init = call[1] as RequestInit;
    expect((init.headers as Record<string, string>)['X-Kestrel-Token']).toBe('tok');
    expect((init.headers as Record<string, string>)['Content-Type']).toBe('application/json');
    expect(JSON.parse(String(init.body))).toEqual({
      path: 'suites/x/v.yaml',
      expected_sha256: 'a',
      ids: ['v1'],
    });
  });

  it('maps 422 to InvalidError listing every issue', async () => {
    mockFetch(() =>
      json({ error: 'validation_failed', errors: ['split: bad', 'direction: bad'] }, 422)
    );
    const err = await rejectVariants('p', 'a', ['v']).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(InvalidError);
    expect((err as InvalidError).errors).toHaveLength(2);
  });

  it('maps 403 guards (no actor, agent session) to RefusedError', async () => {
    mockFetch(() =>
      json({ error: 'actor_not_configured', detail: 'run kestrel config set actor' }, 403)
    );
    const err = await rejectVariants('p', 'a', ['v']).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(RefusedError);
    expect((err as RefusedError).code).toBe('actor_not_configured');
  });

  it('maps read-only 405 to WritesDisabledError', async () => {
    mockFetch(() => json({ error: 'writes_disabled', detail: 'x' }, 405));
    await expect(rejectVariants('p', 'a', ['v'])).rejects.toBeInstanceOf(WritesDisabledError);
  });

  it('unreviewed changes arrive as a ConflictError with ids', async () => {
    mockFetch(() =>
      json({ error: 'unreviewed_changes', detail: 'review first', ids: ['v2'] }, 409)
    );
    const err = (await rejectVariants('p', 'a', ['v']).catch((e: unknown) => e)) as ConflictError;
    expect(err.code).toBe('unreviewed_changes');
    expect(err.ids).toEqual(['v2']);
  });
});

describe('reads', () => {
  it('turns a payload that does not match the schema into a DriftError (never a blank screen)', async () => {
    mockFetch(() => json({ path: 'p', sha256: 's', variant_set: { nope: true } }));
    await expect(fetchVariantSet('p')).rejects.toBeInstanceOf(DriftError);
  });
});
