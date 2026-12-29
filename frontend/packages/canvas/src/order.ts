// Decides which of two linked blocks comes first, so that data moves from left to right.
import type { Flow } from "@volery/engine/graph";

/** `weight` is a whole number, because the layout can run forever on fractions. `guess` is true if the code does not show which way data moves. Then what is used goes before what uses it. */
export interface Step { from: string; to: string; weight: number; guess: boolean }

/** `count` says how much of `from` uses `to`. */
export interface Use { from: string; to: string; count: number }

/** One step for each pair of linked blocks, those with the most evidence first. Where two blocks use each other, the one used more goes first. */
export function steps(flows: Flow[], uses: Use[]): Step[] {
  const pairs = new Map<string, { a: string; b: string; handoffs: number; oneWay: number; used: number }>();
  const pair = (x: string, y: string) => { // the numbers count towards `a` going first
    const [a, b] = x < y ? [x, y] : [y, x], key = `${a}\n${b}`;
    return pairs.get(key) ?? pairs.set(key, { a, b, handoffs: 0, oneWay: 0, used: 0 }).get(key)!;
  };
  for (const u of uses) if (u.from !== u.to) { const p = pair(u.to, u.from); p.used += u.to === p.a ? u.count : -u.count; }
  for (const f of flows) if (f.from !== f.to) {
    const p = pair(f.from, f.to), n = f.from === p.a ? f.count : -f.count;
    if (f.kind === "handoff") p.handoffs += n; else p.oneWay += n;
  }
  return [...pairs.values()].map(({ a, b, handoffs, oneWay, used }) => {
    const shown = handoffs || oneWay, forward = (shown || used) >= 0;
    return { from: forward ? a : b, to: forward ? b : a, weight: handoffs ? 2 + Math.abs(handoffs) * 2 : oneWay ? 2 : 1, guess: !shown, used: Math.abs(used) };
  }).sort((x, y) => y.weight - x.weight || (x.guess ? y.used - x.used : 0) || x.from.localeCompare(y.from) || x.to.localeCompare(y.to)).map(({ used, ...step }) => step);
}

/** Leaves out a step that would close a loop. A guess counts only for a block that has no evidence. */
export function order(ranked: Step[]): Step[] {
  const known = new Set(ranked.filter((s) => !s.guess).flatMap((s) => [s.from, s.to])), next = new Map<string, string[]>();
  return ranked.filter((s) => {
    if ((s.guess && known.has(s.from) && known.has(s.to)) || reaches(next, s.to, s.from)) return false;
    next.set(s.from, [...(next.get(s.from) ?? []), s.to]);
    return true;
  });
}

function reaches(next: Map<string, string[]>, from: string, to: string): boolean {
  const seen = new Set([from]);
  for (const n of seen) { if (n === to) return true; for (const m of next.get(n) ?? []) seen.add(m); } // a Set also visits what is added on the way
  return false;
}

/** Leaves out a step when a longer route already leads the same way, so the main path stays readable. */
export function mainPath(path: Step[]): Step[] {
  const next = new Map<string, string[]>();
  for (const s of path) next.set(s.from, [...(next.get(s.from) ?? []), s.to]);
  return path.filter((s) => !next.get(s.from)!.some((n) => n !== s.to && reaches(next, n, s.to)));
}
