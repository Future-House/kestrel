/** Labels and meanings of backend enum values (kept next to the schemas they describe). */
import type {
  DesignStatus,
  Direction,
  GraderKind,
  MetricStatus,
  Provenance,
  Split,
  VariantKind,
  VariantOutcome,
} from './schemas';

export const DIMENSION_ORDER = [
  'construct_validity',
  'diagnostic_sensitivity',
  'integrity',
  'executability',
  'reproducibility',
  'researcher_efficiency',
  'resource_use',
];

export function dimensionLabel(d: string): string {
  return d.replace(/_/g, ' ').replace(/^\w/, c => c.toUpperCase());
}

export function sortDimensions(ds: Iterable<string>): string[] {
  const rank = (d: string) => {
    const i = DIMENSION_ORDER.indexOf(d);
    return i === -1 ? DIMENSION_ORDER.length : i;
  };
  return [...new Set(ds)].sort((a, b) => rank(a) - rank(b) || a.localeCompare(b));
}

export const METRIC_STATUS_LABEL: Record<MetricStatus, string> = {
  computed: 'computed',
  not_applicable: 'n/a',
  missing_label: 'awaiting label',
  error: 'error',
};

export const METRIC_STATUS_HELP: Record<MetricStatus, string> = {
  computed: 'Value computed from the run.',
  not_applicable: 'Not applicable here (e.g. no artifact, or nothing to measure). Not a zero.',
  missing_label: 'Needs an expert label that has not been provided. Never imputed.',
  error: 'The metric failed to compute. See detail.',
};

export const DESIGN_STATUS_LABEL: Record<DesignStatus, string> = {
  supported: 'supported',
  unsupported: 'unsupported',
  failed: 'failed',
  import_only: 'import only',
};

export const SPLIT_LABEL: Record<Split, string> = { dev: 'Dev', heldout: 'Held-out' };

export const PROVENANCE_LABEL: Record<Provenance, string> = {
  synthetic_fixture: 'Synthetic fixture',
  real_permissioned: 'Real (permissioned)',
  public_dataset: 'Public dataset',
  expert_authored: 'Expert-authored',
  generated: 'Model-generated',
};

export const OUTCOME_LABEL: Record<VariantOutcome, string> = {
  detected: 'detected',
  missed: 'missed',
  wrong_direction: 'wrong direction',
  false_alarm: 'false alarm',
  no_false_alarm: 'no false alarm',
  no_data: 'no data',
  error: 'error',
};

export type Tone = 'good' | 'bad' | 'neutral' | 'warn';

export const OUTCOME_TONE: Record<VariantOutcome, Tone> = {
  detected: 'good',
  no_false_alarm: 'good',
  missed: 'warn',
  wrong_direction: 'bad',
  false_alarm: 'bad',
  no_data: 'neutral',
  error: 'bad',
};

export const DIRECTION_LABEL: Record<Direction, string> = {
  degrade: 'degrade',
  improve: 'improve',
  none: 'no change (control)',
};

export const VARIANT_KIND_LABEL: Record<VariantKind, string> = {
  mutated: 'mutated',
  ablated: 'ablated',
  improved: 'improved',
  neutral: 'neutral',
};

/** Grader kinds Kestrel can grade deterministically offline (see execution/graders.py). */
export const OFFLINE_GRADER_KINDS: ReadonlySet<GraderKind> = new Set<GraderKind>([
  'exact_match',
  'multiple_choice',
  'numeric_tolerance',
  'keyword_rubric',
  'tool_call_predicate',
  'code_static_check',
]);
