import type { Snapshot } from '@/data';

/** Newest entry per path, so one busy file does not flood the list. */
export function latestPerPath(entries: Snapshot[], limit = 12): Snapshot[] {
  const seen = new Set<string>();
  const out: Snapshot[] = [];
  for (const e of entries) {
    if (seen.has(e.path) || e.path.endsWith('.log.jsonl')) continue;
    seen.add(e.path);
    out.push(e);
    if (out.length >= limit) break;
  }
  return out;
}
