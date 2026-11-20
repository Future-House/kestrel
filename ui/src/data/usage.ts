import { z } from 'zod';

const text = z.string().nullable();
const number = z.number().nullable();
const counts = z.object({ input: number, output: number, usd: number });
const coverage = z.object({
  known_usd: number,
  with_cost: z.number(),
  executions: z.number(),
  conflicting_costs: z.number(),
});
const harvest = z.object({
  key: z.string(),
  run_id: text,
  project_id: text,
  pipeline: text,
  session_id: text,
  status: z.string(),
  usage_status: z.string(),
  coverage,
  session_and_this_project_usd: number.optional(),
});

export const UsageIndex = z.object({
  harvest_scope: z.enum(['disabled', 'available', 'unavailable']),
  harvests: z.array(harvest),
  projects: z.array(
    z.object({
      project_id: z.string(),
      runs: z.number(),
      coverage,
      cross_project_excluded: z.number(),
    })
  ),
  benches: z.array(
    z.object({ run_id: z.string(), suite_id: text, status: z.string(), created: text })
  ),
});

export const harvestExecution = counts.extend({
  execution_id: z.string(),
  association: z.string(),
  shared: z.boolean(),
  created_at: text,
  started_at: text,
  ended_at: text,
  metadata_file: text,
  parent_assertions: z.array(z.object({ field: z.string(), id: z.string() })),
  conflicts: z.array(z.string()),
  by_model: z.array(counts.extend({ model: text })),
});

export const HarvestUsage = harvest.extend({
  usage_http: number,
  foreign_excluded: z.number(),
  remainder: counts,
  remainder_scope: z.string().optional(),
  executions: z.array(harvestExecution),
});

const tokens = counts
  .pick({ input: true, output: true })
  .extend({ total: number, cached: number, reasoning: number });
const cost = z.object({ amount: number, currency: text, kind: z.string() }).nullable();
export const snapshot = z
  .object({
    execution_id: text,
    scope: z.string(),
    source: z.string(),
    completeness: z.string(),
    provider: text,
    model: text,
    includes_children: z.boolean().nullable(),
    child_overlap: z.string(),
    collected_at: text,
    started_at: text,
    ended_at: text,
    elapsed_seconds: number,
    tokens,
    child_tokens: tokens.nullable(),
    cost,
    child_cost: cost,
    by_model: z.array(z.object({ model: z.string(), provider: text, tokens, cost })),
  })
  .nullable();

export const BenchUsage = z.object({
  run_id: z.string(),
  groups: z.array(
    z.object({
      case_id: z.string(),
      designer: z.string(),
      unavailable: z.boolean(),
      results: z.array(
        z.object({
          agent: z.string(),
          variant: text,
          status: z.string(),
          usage: snapshot,
          tasks: z.array(z.object({ task_id: z.string(), status: z.string(), usage: snapshot })),
        })
      ),
    })
  ),
});

export type Snapshot = z.infer<typeof snapshot>;
export type UsageCoverage = z.infer<typeof coverage>;
export type HarvestUsage = z.infer<typeof HarvestUsage>;
export type BenchUsage = z.infer<typeof BenchUsage>;
export type UsageIndex = z.infer<typeof UsageIndex>;
