/** Tiny hash router: deep-linkable, no dependency, works from any static file server. */
import { useSyncExternalStore } from 'react';

export const RUN_TABS = ['overview', 'metrics', 'variants', 'artifacts'] as const;
export type RunTab = (typeof RUN_TABS)[number];

export type Route =
  | { name: 'runs' }
  | { name: 'usage' }
  | { name: 'usage_run'; kind: 'harvest' | 'bench'; key: string }
  | { name: 'run'; runId: string; tab: RunTab }
  | { name: 'artifact'; runId: string; caseId: string; designer: string }
  | { name: 'ws' }
  | { name: 'ws_variants'; path: string }
  | { name: 'ws_doc'; path: string }
  | { name: 'ws_diff'; path: string }
  | { name: 'ws_launch'; suite: string }
  | { name: 'ws_job'; runId: string }
  | { name: 'not_found'; hash: string };

function isRunTab(s: string | undefined): s is RunTab {
  return s !== undefined && (RUN_TABS as readonly string[]).includes(s);
}

export function parseHash(hash: string): Route {
  const path = hash.replace(/^#/, '').replace(/^\/+|\/+$/g, '');
  if (path === '' || path === 'runs') return { name: 'runs' };
  let parts: string[];
  try {
    parts = path.split('/').map(decodeURIComponent);
  } catch {
    return { name: 'not_found', hash };
  }
  const [head, runId, a, b, c, ...rest] = parts;
  if (head === 'ws') return parseWorkspace(parts.slice(1), hash);
  if (head === 'usage') {
    if (parts.length === 1) return { name: 'usage' };
    if (parts.length === 3 && (runId === 'harvest' || runId === 'bench') && a)
      return { name: 'usage_run', kind: runId, key: a };
    return { name: 'not_found', hash };
  }
  if (head !== 'runs' || !runId || rest.length) return { name: 'not_found', hash };
  if (a === undefined) return { name: 'run', runId, tab: 'overview' };
  if (a === 'artifacts' && b && c) return { name: 'artifact', runId, caseId: b, designer: c };
  if (isRunTab(a) && b === undefined) return { name: 'run', runId, tab: a };
  return { name: 'not_found', hash };
}

function parseWorkspace(parts: string[], hash: string): Route {
  const [kind, arg, extra] = parts;
  if (kind === undefined) return { name: 'ws' };
  if (!arg || extra !== undefined) return { name: 'not_found', hash };
  switch (kind) {
    case 'variants':
      return { name: 'ws_variants', path: arg };
    case 'doc':
      return { name: 'ws_doc', path: arg };
    case 'diff':
      return { name: 'ws_diff', path: arg };
    case 'launch':
      return { name: 'ws_launch', suite: arg };
    case 'jobs':
      return { name: 'ws_job', runId: arg };
    default:
      return { name: 'not_found', hash };
  }
}

const enc = encodeURIComponent;

export function href(route: Route): string {
  switch (route.name) {
    case 'runs':
      return '#/';
    case 'usage':
      return '#/usage';
    case 'usage_run':
      return `#/usage/${route.kind}/${enc(route.key)}`;
    case 'run':
      return route.tab === 'overview'
        ? `#/runs/${enc(route.runId)}`
        : `#/runs/${enc(route.runId)}/${route.tab}`;
    case 'artifact':
      return `#/runs/${enc(route.runId)}/artifacts/${enc(route.caseId)}/${enc(route.designer)}`;
    case 'ws':
      return '#/ws';
    case 'ws_variants':
      return `#/ws/variants/${enc(route.path)}`;
    case 'ws_doc':
      return `#/ws/doc/${enc(route.path)}`;
    case 'ws_diff':
      return `#/ws/diff/${enc(route.path)}`;
    case 'ws_launch':
      return `#/ws/launch/${enc(route.suite)}`;
    case 'ws_job':
      return `#/ws/jobs/${enc(route.runId)}`;
    case 'not_found':
      return route.hash;
  }
}

function subscribe(cb: () => void): () => void {
  window.addEventListener('hashchange', cb);
  return () => window.removeEventListener('hashchange', cb);
}

export function useRoute(): Route {
  const hash = useSyncExternalStore(subscribe, () => window.location.hash);
  return parseHash(hash);
}

export function navigate(route: Route): void {
  window.location.hash = href(route);
}
