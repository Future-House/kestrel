/**
 * Runtime schemas for every file shape the UI reads. This file (with ./validate.ts) is the
 * ONLY place that knows the backend's JSON layout; components consume the inferred types.
 *
 * Sources of truth:
 * - EvaluationArtifact, Variant: backend JSON Schema snapshots in ./schemas/*.schema.json
 *   (`npm run schema:sync`); field parity is enforced by schemas.parity.test.ts.
 * - run.json (`kestrel.bench_run/v3`): mirrors `kestrel/models/run.py` (`BenchRun`). The backend
 *   has no JSON Schema snapshot for it yet (`kestrel schema run` is not wired into
 *   sync-schemas.mjs); tests/api/test_real_run.py and the fixtures guard it meanwhile.
 *
 * Policy: objects are strict. Unknown keys are stripped and reported as drift warnings (the
 * view still renders); missing/mistyped fields and unknown values of honesty-critical enums
 * (metric status, provenance, split, outcomes) are hard errors shown in a drift panel.
 * Descriptive strings that the backend extends often (designer kind, area) are plain strings.
 */
import { z } from 'zod';

// The API migrates v1/v2 files to v3 on read (`migrated_from` records the original).
export const RUN_SCHEMA_VERSIONS = ['kestrel.bench_run/v3'] as const;
export const ARTIFACT_SCHEMA_VERSIONS = ['kestrel.evaluation_artifact/v2'] as const;
export const API_VERSIONS = ['kestrel.api/v1'] as const;

const str = z.string();
const nstr = z.string().nullable();
const num = z.number();
const nnum = z.number().nullable();
const json = z.unknown();
const jsonRecord = z.record(z.string(), json);

// ---------------------------------------------------------------- enums
export const Split = z.enum(['dev', 'heldout']);
export const Provenance = z.enum([
  'synthetic_fixture',
  'real_permissioned',
  'public_dataset',
  'expert_authored',
  'generated',
]);
export const MetricStatus = z.enum(['computed', 'not_applicable', 'missing_label', 'error']);
export const MetricTier = z.enum(['core', 'request', 'user']);
export const DesignStatus = z.enum(['supported', 'unsupported', 'failed', 'import_only']);
export const VariantKind = z.enum(['mutated', 'ablated', 'improved', 'neutral']);
export const Direction = z.enum(['degrade', 'improve', 'none']);
export const VariantOutcome = z.enum([
  'detected',
  'missed',
  'wrong_direction',
  'false_alarm',
  'no_false_alarm',
  'no_data',
  'error',
]);
export const VariantStatus = z.enum(['proposed', 'approved', 'rejected']);
export const OperationAction = z.enum([
  'mutation',
  'remove_component',
  'enable_component',
  'noop',
  'cosmetic',
]);
export const GraderKind = z.enum([
  'exact_match',
  'multiple_choice',
  'numeric_tolerance',
  'keyword_rubric',
  'tool_call_predicate',
  'code_static_check',
  'llm_judge',
  'human_review',
  'unknown',
]);
export const ConstructKind = z.enum([
  'reasoning',
  'factual_recall',
  'procedural',
  'tool_use',
  'coding',
  'unknown',
]);
export const ReviewStatus = z.enum(['draft', 'needs_review', 'verified', 'approved', 'rejected']);

// ---------------------------------------------------------------- shared records
export const ManualIntervention = z.strictObject({
  timestamp: str,
  actor: str,
  action: str,
  target: str,
  details: jsonRecord,
});

// ---------------------------------------------------------------- variants
export const VariantOperation = z.strictObject({
  action: OperationAction,
  component_id: nstr,
  ref: nstr,
  params: jsonRecord,
});
export const ExpectedEffect = z.strictObject({ capability: nstr, direction: Direction });
export const Variant = z.strictObject({
  id: str,
  kind: VariantKind,
  description: str,
  operation: VariantOperation,
  expected_effect: ExpectedEffect,
  split: Split,
  targets: z.array(str),
  rationale: str,
  source: str,
  status: VariantStatus,
  approved_by: nstr,
  proposal_hash: nstr,
});

export const VariantDetection = z.strictObject({
  variant_id: str,
  kind: VariantKind,
  split: Split,
  expected_direction: Direction,
  expected_capability: nstr,
  relevant: z.boolean(),
  n_paired_tasks: z.number().int(),
  reference_mean: nnum,
  variant_mean: nnum,
  effect: nnum,
  ci95: z.tuple([num, num]).nullable(),
  p_value: nnum,
  ci_excludes_zero: z.boolean().nullable(),
  outcome: VariantOutcome,
  detected: z.boolean().nullable(),
  false_alarm: z.boolean().nullable(),
  threshold: num,
  error: nstr,
  version: str,
});

// ---------------------------------------------------------------- metrics & outcomes
export const MetricResult = z.strictObject({
  metric_id: str,
  metric_version: str,
  dimension: str,
  tier: MetricTier,
  method: str,
  status: MetricStatus,
  value: nnum,
  higher_is_better: z.boolean().nullable(),
  detail: str,
  evidence: jsonRecord,
});

export const DesignOutcome = z.strictObject({
  designer: str,
  case_id: str,
  status: DesignStatus,
  reason: str,
  artifact_path: nstr,
  wall_time_seconds: nnum,
});

export const DesignerInfo = z.strictObject({
  name: str,
  version: str,
  kind: str,
  description: str,
  requires_network: z.boolean(),
  requires_paid_api: z.boolean(),
  upstream: nstr,
});

// ---------------------------------------------------------------- run.json
export const CaseInfo = z.strictObject({ split: Split, area: str, domain: str });

export const VariantSetRef = z.strictObject({
  path: str,
  sha256: nstr,
  log: str,
  manual_interventions: z.number().int(),
  by_action: z.record(z.string(), z.number().int()),
  actors: z.array(str),
});

export const AgentConfig = z.strictObject({ kind: str, kwargs: jsonRecord, spec: nstr });

export const Suite = z.strictObject({
  suite_id: str,
  version: str,
  provenance: Provenance,
  fingerprint: str,
  cases: z.record(z.string(), CaseInfo),
  variants: z.array(Variant),
  variant_set: VariantSetRef.nullable(),
  agent: AgentConfig.nullable(),
  agent_spec_hash: nstr,
  detection_threshold: num,
});

export const RunConfig = z.strictObject({
  suite_path: str,
  designers: z.array(str),
  split: str,
  case_ids: z.array(str),
  seed: z.number().int(),
  imports_dir: nstr,
  hf_cache_dir: nstr.optional(),
  allow_paid_api: z.boolean(),
  run_variants: z.boolean(),
  aggregation: jsonRecord.nullable(),
  metric_profile: z.strictObject({ name: str, hash: str }).nullable(),
  preregistration: z.strictObject({ study_id: str, lock_hash: nstr }).nullable(),
  designer_info: z.record(z.string(), DesignerInfo),
});

export const Environment = z.strictObject({
  kestrel_version: str,
  python: str,
  platform: str,
  packages: z.record(z.string(), nstr),
  git_commit: nstr,
});

/** case_id -> designer -> T */
const byCaseDesigner = <T extends z.ZodType>(t: T) => z.record(z.string(), z.record(z.string(), t));

export const Aggregate = z.strictObject({
  value: nnum,
  used: z.array(str),
  missing: z.array(str),
});

export const Caveat = z.strictObject({ id: str, text: str });

/** A byte-for-byte copy of an input file inside the run directory. */
export const InputFile = z.strictObject({ path: str, source: str, sha256: str });
export const RunInputs = z.strictObject({
  suite_manifest: InputFile,
  cases: z.record(z.string(), InputFile),
  agent_spec: InputFile.nullable().default(null),
  variant_set: InputFile.nullable().default(null),
  variant_log: InputFile.nullable().default(null),
  metric_profile: InputFile.nullable().default(null),
  preregistration: InputFile.nullable().default(null),
});

export const Run = z.strictObject({
  schema_version: z.enum(RUN_SCHEMA_VERSIONS),
  run_id: str,
  created: str,
  suite: Suite,
  config: RunConfig,
  environment: Environment,
  /** null only for runs migrated from v1/v2 (inputs were not snapshotted then). */
  inputs: RunInputs.nullable(),
  outcomes: z.array(DesignOutcome),
  metrics: byCaseDesigner(z.array(MetricResult)),
  detections: byCaseDesigner(z.array(VariantDetection)),
  aggregates: byCaseDesigner(Aggregate),
  caveats: z.array(Caveat),
  migrated_from: nstr,
});

// ---------------------------------------------------------------- EvaluationArtifact v2
export const GraderSpec = z.strictObject({
  kind: GraderKind,
  params: jsonRecord,
  preserves_source_semantics: z.boolean().nullable(),
});
export const GeneratorInfo = z.strictObject({
  model: str,
  prompt_id: str,
  seed: z.number().int().nullable(),
  notes: str,
});
export const DataSource = z.strictObject({
  source_id: str,
  kind: str,
  uri: str,
  revision: nstr,
  license: nstr,
  provenance: Provenance.nullable(),
  citation: nstr,
  config: nstr,
  split: nstr,
  content_sha256: nstr,
  generator: GeneratorInfo.nullable(),
  expert_reviewed: z.boolean().nullable(),
});
export const Transformation = z.strictObject({
  name: str,
  params: jsonRecord,
  changes_grading_semantics: z.boolean().nullable(),
});
export const SourceRef = z.strictObject({
  source_id: str,
  original_item_id: str,
  transformations: z.array(Transformation),
});
export const EvalTask = z.strictObject({
  task_id: str,
  construct_ids: z.array(str),
  family: str,
  construct_kind: ConstructKind,
  prompt: str,
  context: jsonRecord,
  options: z.array(str).nullable(),
  reference: json,
  grader: GraderSpec,
  required_tools: z.array(str),
  source: SourceRef.nullable(),
  split: Split.nullable(),
  tags: z.array(str),
});
export const Construct = z.strictObject({
  id: str,
  name: str,
  description: str,
  capability_ids: z.array(str),
  construct_kind: ConstructKind,
});
export const SelectionProcedure = z.strictObject({
  method: str,
  seed: z.number().int().nullable(),
  params: jsonRecord,
  excluded: z.array(jsonRecord),
});
export const GenerationRecord = z.strictObject({
  designer: str,
  designer_version: str,
  models: z.array(str),
  prompt_ids: z.array(str),
  sampling: jsonRecord,
  wall_time_seconds: nnum,
  cost_usd: nnum,
  manual_interventions: z.number().int().nullable(),
  notes: str,
});
export const RecipeRef = z.strictObject({ recipe_id: str, sha256: str, uri: nstr });
export const ReviewRecord = z.strictObject({
  status: ReviewStatus,
  verifier_version: str,
  failed_checks: z.array(str),
  open_items: z.array(str),
  decisions: z.array(ManualIntervention),
});
export const Artifact = z.strictObject({
  schema_version: z.enum(ARTIFACT_SCHEMA_VERSIONS),
  artifact_id: str,
  case_id: str,
  title: str,
  constructs: z.array(Construct),
  tasks: z.array(EvalTask),
  sources: z.array(DataSource),
  selection: SelectionProcedure.nullable(),
  generation: GenerationRecord,
  known_gaps: z.array(str),
  recipe: RecipeRef.nullable(),
  review: ReviewRecord.nullable(),
  extra: jsonRecord,
});

// ---------------------------------------------------------------- local API envelopes
export const RunSummary = z.strictObject({
  run_id: str,
  error: nstr,
  schema_version: nstr,
  created: nstr,
  suite_id: nstr,
  suite_version: nstr,
  provenance: Provenance.nullable(),
  n_cases: z.number().int().nullable(),
  n_dev_cases: z.number().int().nullable(),
  n_heldout_cases: z.number().int().nullable(),
  designers: z.array(str),
  has_aggregation: z.boolean().nullable(),
});
export const RunsResponse = z.strictObject({
  api_version: z.enum(API_VERSIONS),
  runs: z.array(RunSummary),
});
export const RunResponse = z.strictObject({
  api_version: z.enum(API_VERSIONS),
  path: str,
  run: json,
});
export const ArtifactResponse = z.strictObject({
  api_version: z.enum(API_VERSIONS),
  path: str,
  artifact: json,
  semantic_errors: z.array(str),
});
export const ApiErrorBody = z.looseObject({
  error: str,
  detail: str.optional(),
  file: str.optional(),
  schema_version: nstr.optional(),
  errors: z.array(str).optional(),
});
export const Health = z.looseObject({
  api_version: str,
  kestrel_version: str,
  read_only: z.boolean(),
});

// ---------------------------------------------------------------- inferred types
export type Split = z.infer<typeof Split>;
export type Provenance = z.infer<typeof Provenance>;
export type MetricStatus = z.infer<typeof MetricStatus>;
export type MetricTier = z.infer<typeof MetricTier>;
export type DesignStatus = z.infer<typeof DesignStatus>;
export type VariantKind = z.infer<typeof VariantKind>;
export type Direction = z.infer<typeof Direction>;
export type VariantOutcome = z.infer<typeof VariantOutcome>;
export type GraderKind = z.infer<typeof GraderKind>;
export type Variant = z.infer<typeof Variant>;
export type VariantDetection = z.infer<typeof VariantDetection>;
export type MetricResult = z.infer<typeof MetricResult>;
export type DesignOutcome = z.infer<typeof DesignOutcome>;
export type DesignerInfo = z.infer<typeof DesignerInfo>;
export type CaseInfo = z.infer<typeof CaseInfo>;
export type Run = z.infer<typeof Run>;
export type Caveat = z.infer<typeof Caveat>;
export type InputFile = z.infer<typeof InputFile>;
export type EvalTask = z.infer<typeof EvalTask>;
export type DataSource = z.infer<typeof DataSource>;
export type SelectionProcedure = z.infer<typeof SelectionProcedure>;
export type GenerationRecord = z.infer<typeof GenerationRecord>;
export type Artifact = z.infer<typeof Artifact>;
export type RunSummary = z.infer<typeof RunSummary>;
export type Health = z.infer<typeof Health>;
export type ApiErrorBody = z.infer<typeof ApiErrorBody>;
