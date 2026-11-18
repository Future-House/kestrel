/**
 * Workspace events (SSE) as a tiny external store. Screens call `useFileVersion(path)` and refetch
 * when it changes, so edits by an agent, an editor, or the CLI show up without a manual reload.
 */
import { createContext, useContext, useSyncExternalStore } from 'react';
import type { ApiEvent } from '@/data';

export interface ChangeInfo {
  n: number;
  by: 'api' | 'external';
  sha256: string | null;
}
interface Snapshot {
  total: number;
  files: Record<string, ChangeInfo>;
  jobs: Record<string, string>;
  connected: boolean;
  problem: string | null;
}

export class EventStore {
  private snap: Snapshot = { total: 0, files: {}, jobs: {}, connected: false, problem: null };
  private listeners = new Set<() => void>();
  subscribe = (l: () => void) => {
    this.listeners.add(l);
    return () => this.listeners.delete(l);
  };
  getSnapshot = () => this.snap;
  private set(next: Snapshot) {
    this.snap = next;
    this.listeners.forEach(l => l());
  }
  push(e: ApiEvent) {
    const s = this.snap;
    if (e.type === 'file_changed') {
      const prev = s.files[e.path];
      this.set({
        ...s,
        total: s.total + 1,
        connected: true,
        problem: null,
        files: { ...s.files, [e.path]: { n: (prev?.n ?? 0) + 1, by: e.by, sha256: e.sha256 } },
      });
    } else if (e.type === 'job_status') {
      this.set({
        ...s,
        total: s.total + 1,
        connected: true,
        jobs: { ...s.jobs, [e.run_id]: e.state },
      });
    } else if (!s.connected || s.problem) {
      this.set({ ...s, connected: true, problem: null });
    }
  }
  problem(msg: string) {
    this.set({ ...this.snap, connected: false, problem: msg });
  }
}

export const EventsCtx = createContext<EventStore>(new EventStore());

export function useEventSnapshot(): Snapshot {
  const store = useContext(EventsCtx);
  return useSyncExternalStore(store.subscribe, store.getSnapshot);
}

/** Number that changes whenever any of `paths` (or, if none given, any file) changes. */
export function useFileVersion(...paths: string[]): number {
  const s = useEventSnapshot();
  if (paths.length === 0) return s.total;
  return paths.reduce((n, p) => n + (s.files[p]?.n ?? 0), 0);
}

export function useFileChange(path: string): ChangeInfo | undefined {
  return useEventSnapshot().files[path];
}
