// Places blocks in columns, so that most steps point right. Blocks with no steps go below the rest. The same input always gives the same places.
import dagre from "@dagrejs/dagre";
import type { Step } from "./order.ts";

export interface Box { id: string; height: number }
export interface Spot { x: number; y: number }
export interface Spacing { width: number; column: number; gap: number; rows: number }

/** Returns the middle of each block's left edge, so a block can change height without moving. */
export function layout(all: Box[], steps: Step[], { width, column, gap, rows }: Spacing): Map<string, Spot> {
  const joined = new Set(steps.flatMap((s) => [s.from, s.to])), boxes = all.filter((b) => joined.has(b.id)), alone = all.filter((b) => !joined.has(b.id));
  const g = new dagre.graphlib.Graph();
  g.setGraph({ rankdir: "LR", acyclicer: "greedy" });
  g.setDefaultEdgeLabel(() => ({}));
  for (const b of boxes) g.setNode(b.id, { width, height: b.height });
  for (const s of steps) g.setEdge(s.from, s.to, { weight: s.weight });
  if (boxes.length) dagre.layout(g);

  // dagre leaves room to route every link, but the map draws only the selection's. Keep its columns and order, not its gaps.
  const ranks = new Map<number, Box[]>();
  for (const b of boxes) { const x = g.node(b.id).x; ranks.set(x, [...(ranks.get(x) ?? []), b]); }
  const columns = [...ranks].sort(([a], [b]) => a - b).flatMap(([, list]) => {
    list.sort((a, b) => g.node(a.id).y - g.node(b.id).y || a.id.localeCompare(b.id));
    return Array.from({ length: Math.ceil(list.length / rows) }, (_, i) => list.slice(i * rows, (i + 1) * rows));
  });

  const spots = new Map<string, Spot>(), placed: { x: number; top: number; bottom: number }[] = [];
  columns.forEach((list, c) => {
    const x = c * column, total = list.reduce((sum, b) => sum + b.height + gap, -gap);
    let top = -total / 2 + (list.length % 2 === columns[0]!.length % 2 && c % 2 ? (gap + 40) / 2 : 0); // stagger neighbors
    for (const b of list) {
      for (const p of placed.filter((p) => x < p.x + width + 8).sort((a, b) => a.top - b.top)) if (top < p.bottom + 8 && p.top < top + b.height + 8) top = p.bottom + 8;
      spots.set(b.id, { x, y: top + b.height / 2 });
      placed.push({ x, top, bottom: top + b.height });
      top += b.height + gap;
    }
  });
  const across = Math.max(4, columns.length), below = placed.length ? Math.max(...placed.map((p) => p.bottom)) + 60 : 0, tallest = Math.max(0, ...alone.map((b) => b.height));
  alone.forEach((b, i) => spots.set(b.id, { x: (i % across) * column, y: below + Math.floor(i / across) * (tallest + 20) + tallest / 2 }));
  return spots;
}
