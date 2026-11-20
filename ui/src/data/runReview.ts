import { z } from 'zod';
import { harvestExecution, snapshot } from './usage';

export const RunCatalog = z.object({
  runs: z.array(
    z.object({
      run_id: z.string(),
      label: z.string(),
      kind: z.enum(['benchmark', 'batch result', 'provider run']),
      group: z.string().optional(),
    })
  ),
});

export type RunCatalogEntry = z.infer<typeof RunCatalog>['runs'][number];

export const TrajectoryHistory = z.object({
  offset: z.number().int().nonnegative(),
  next_offset: z.number().int().nonnegative().nullable(),
  states: z.array(z.object({
    index: z.number().int().nonnegative(),
    bytes: z.number().int().nonnegative(),
    preview: z.string().nullable(),
    truncated: z.boolean(),
  })),
});

const metric = z.object({
  metric_id: z.string(),
  metric_version: z.string(),
  unit: z.string().nullable(),
  dimension: z.string(),
  tier: z.string(),
  method: z.string(),
  status: z.string(),
  value: z.number().nullable(),
  higher_is_better: z.boolean().nullable(),
});

export const RunReview = z.object({
  schema_version: z.literal('kestrel.run_review/v1'),
  run_id: z.string(),
  provenance: z.record(z.string(), z.string().nullable()),
  nodes: z.array(
    z.object({
      id: z.string(),
      kind: z.string(),
      label: z.string(),
      parent: z.string().nullable(),
      evidence: z.array(z.string()),
      metrics: z.array(metric),
      usage: snapshot,
      execution: harvestExecution.nullable(),
      score: z.number().nullable(),
      status: z.string().nullable(),
      history_trajectory_id: z.string().optional(),
      activity: z
        .array(
          z.object({
            kind: z.string(),
            text: z.string(),
            role: z.string().optional(),
            name: z.string().optional(),
          })
        )
        .optional(),
    })
  ),
  links: z.array(
    z.object({ from: z.string(), to: z.string(), kind: z.string(), evidence: z.string() })
  ),
});

export type RunReview = z.infer<typeof RunReview>;
export type ReviewNode = RunReview['nodes'][number];

export const traceMetrics = [
  'Provider-reported LLM cost (USD)',
  'Input tokens',
  'Output tokens',
  'Task grade',
  'Elapsed (s)',
] as const;
export type TraceMetric = (typeof traceMetrics)[number];

// Fixed display domains. Resource metrics use log(1 + value) so zero remains on the ramp.
export const traceScaleTicks: Record<TraceMetric, readonly [number, number, number]> = {
  'Provider-reported LLM cost (USD)': [0, 10, 100],
  'Input tokens': [0, 1_000, 1_000_000],
  'Output tokens': [0, 1_000, 1_000_000],
  'Task grade': [0, 0.5, 1],
  'Elapsed (s)': [0, 60, 3_600],
};

export function traceScalePosition(metric: TraceMetric, value: number): number {
  const cap = traceScaleTicks[metric][2];
  const clipped = Math.max(0, Math.min(value, cap));
  return metric === 'Task grade' ? clipped / cap : Math.log1p(clipped) / Math.log1p(cap);
}

export function traceValue(node: ReviewNode, metric: TraceMetric): number | null {
  const { execution, usage } = node;
  switch (metric) {
    case 'Provider-reported LLM cost (USD)': {
      if (execution) return execution.usd;
      const cost = usage?.cost;
      if (cost?.currency !== 'USD' || cost.amount == null) return null;
      if (cost.kind === 'provider_observed') return cost.amount;
      // Maintainer-written demo counts. Estimates from other sources stay off this column.
      if (usage?.source === 'synthetic_fixture' && cost.kind === 'estimate') return cost.amount;
      return null;
    }
    case 'Input tokens':
      return execution ? execution.input : (usage?.tokens.input ?? null);
    case 'Output tokens':
      return execution ? execution.output : (usage?.tokens.output ?? null);
    case 'Task grade':
      return node.score;
    case 'Elapsed (s)': {
      if (!execution) return usage?.elapsed_seconds ?? null;
      if (
        !execution.started_at ||
        !execution.ended_at ||
        ![execution.started_at, execution.ended_at].every(t => /(?:Z|[+-]\d\d:\d\d)$/.test(t))
      )
        return null;
      const seconds = (Date.parse(execution.ended_at) - Date.parse(execution.started_at)) / 1000;
      return Number.isFinite(seconds) && seconds >= 0 ? seconds : null;
    }
  }
}

// Presentation order only: a node's table parent is not evidence of provider parentage.
export type ReviewRow = {
  node: ReviewNode;
  depth: number;
  descendants: number;
  subtree: ReviewNode[];
};

export function nestedRows(nodes: ReviewNode[]): ReviewRow[] {
  const rows: Omit<ReviewRow, 'subtree'>[] = [];
  const groups = new Map<string | null, ReviewNode[]>();
  for (const node of nodes) {
    const siblings = groups.get(node.parent) ?? [];
    siblings.push(node);
    groups.set(node.parent, siblings);
  }
  const stack = (groups.get(null) ?? []).map(node => ({ node, depth: 0 })).reverse();
  const seen = new Set<string>();
  while (stack.length) {
    const row = stack.pop()!;
    if (seen.has(row.node.id)) continue;
    seen.add(row.node.id);
    rows.push({ ...row, descendants: 0 });
    const children = groups.get(row.node.id) ?? [];
    for (let i = children.length - 1; i >= 0; i--)
      stack.push({ node: children[i]!, depth: row.depth + 1 });
  }
  const totals = new Map<string, number>();
  for (let i = rows.length - 1; i >= 0; i--) {
    const row = rows[i]!;
    row.descendants = totals.get(row.node.id) ?? 0;
    const parent = row.node.parent;
    if (parent !== null) totals.set(parent, (totals.get(parent) ?? 0) + row.descendants + 1);
  }
  return rows.map((row, i) => ({
    ...row,
    subtree: rows.slice(i + 1, i + 1 + row.descendants).map(r => r.node),
  }));
}

export function nodeActivity(subtree: readonly ReviewNode[]) {
  const messages = subtree.filter(n => n.kind === 'message');
  const toolCalls = subtree.filter(n => n.kind === 'tool_call');
  const tools = [
    ...new Set(
      toolCalls.map(n => {
        const name = n.label.trim().split(/\s+/)[0];
        return name && name !== n.label ? name : n.label;
      })
    ),
  ];
  return { messages: messages.length, toolCalls: toolCalls.length, tools };
}

export function visibleRows(rows: ReturnType<typeof nestedRows>, collapsed: ReadonlySet<string>) {
  const visible: typeof rows = [];
  for (let i = 0; i < rows.length; i++) {
    const row = rows[i]!;
    visible.push(row);
    if (collapsed.has(row.node.id)) i += row.descendants;
  }
  return visible;
}
