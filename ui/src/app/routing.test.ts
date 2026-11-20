import { describe, expect, it } from 'vitest';
import { href, parseHash, type Route } from './routing';

describe('hash routing', () => {
  it.each<Route>([
    { name: 'runs' },
    { name: 'run', runId: 'ui-demo', tab: 'overview' },
    { name: 'run', runId: 'ui-demo', tab: 'variants' },
    { name: 'artifact', runId: 'r 1', caseId: 'c/x', designer: 'd' },
    { name: 'ws' },
    { name: 'ws_variants', path: 'suites/bench/variants/a b.variants.yaml' },
    { name: 'ws_doc', path: 'suites/bench/cases/x.yaml' },
    { name: 'ws_diff', path: 'suites/bench/agents/a.yaml' },
    { name: 'ws_launch', suite: 'bench' },
    { name: 'ws_job', runId: 'run-1' },
  ])('round-trips %o', route => {
    expect(parseHash(href(route))).toEqual(route);
  });

  it.each([
    '#/nope',
    '#/runs/x/unknown-tab',
    '#/runs/x/report',
    '#/runs/x/artifacts/only-case',
    '#/runs/%E0%A4%A',
    '#/ws/variants',
    '#/ws/bogus/x',
    '#/ws/doc/a/b',
  ])('rejects %s', hash => {
    expect(parseHash(hash).name).toBe('not_found');
  });

  it('treats empty hash as runs list', () => {
    expect(parseHash('')).toEqual({ name: 'runs' });
  });
});
