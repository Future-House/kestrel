/**
 * Pure, display-oriented views over a validated Run/Artifact. No new metrics are computed
 * here: summaries are means of already-computed per-case values (as in report.md), with the
 * count of computed cases and the statuses of the rest always carried alongside.
 */
import type {
  Artifact,
  CaseInfo,
  DesignOutcome,
  DesignStatus,
  DesignerInfo,
  GraderKind,
  MetricResult,
  MetricStatus,
  Run,
  Split,
  VariantDetection,
  VariantOutcome,
} from './schemas';
import { OFFLINE_GRADER_KINDS, sortDimensions } from './semantics';

// ---------------------------------------------------------------- cases
export interface CaseRow extends CaseInfo {
  case_id: string;
}

export function caseRows(run: Run): CaseRow[] {
  return Object.entries(run.suite.cases)
    .map(([case_id, info]) => ({ case_id, ...info }))
    .sort((a, b) => a.split.localeCompare(b.split) || a.case_id.localeCompare(b.case_id));
}

export type SplitFilter = 'all' | Split;

export function casesInSplit(run: Run, split: SplitFilter): string[] {
  return caseRows(run)
    .filter(c => split === 'all' || c.split === split)
    .map(c => c.case_id);
}

// ---------------------------------------------------------------- designers
export interface DesignerAvailability {
  designer: string;
  info: DesignerInfo | null;
  counts: Record<DesignStatus, number>;
  /** reason -> case ids (non-supported outcomes only; reasons are never dropped) */
  reasons: { status: DesignStatus; reason: string; cases: string[] }[];
}

export function designerAvailability(run: Run): DesignerAvailability[] {
  const names = [...run.config.designers];
  for (const o of run.outcomes) if (!names.includes(o.designer)) names.push(o.designer);
  return names.map(designer => {
    const outs = run.outcomes.filter(o => o.designer === designer);
    const counts: Record<DesignStatus, number> = {
      supported: 0,
      unsupported: 0,
      failed: 0,
      import_only: 0,
    };
    const byReason = new Map<string, { status: DesignStatus; reason: string; cases: string[] }>();
    for (const o of outs) {
      counts[o.status] += 1;
      if (o.status === 'supported') continue;
      const reason = o.reason.trim() || '(no reason recorded)';
      const key = `${o.status}\u0000${reason}`;
      const entry = byReason.get(key) ?? { status: o.status, reason, cases: [] };
      entry.cases.push(o.case_id);
      byReason.set(key, entry);
    }
    return {
      designer,
      info: run.config.designer_info[designer] ?? null,
      counts,
      reasons: [...byReason.values()],
    };
  });
}

// ---------------------------------------------------------------- metrics
export interface MetricMeta {
  metric_id: string;
  dimension: string;
  tier: MetricResult['tier'];
  method: string;
  higher_is_better: boolean | null;
  versions: string[];
}

export interface SummaryCell {
  /** Mean of computed values; null when no case computed a value (never shown as 0). */
  mean: number | null;
  computed: number;
  /** Cases in scope: selected split AND metric evaluated for at least one designer. */
  total: number;
  /** Non-computed statuses among cases in scope; `absent` = no record for that case. */
  other: Partial<Record<MetricStatus | 'absent', number>>;
}

export interface MetricSummaryRow extends MetricMeta {
  cells: Record<string, SummaryCell>;
}

function collectMeta(run: Run, caseIds: string[]): Map<string, MetricMeta> {
  const meta = new Map<string, MetricMeta>();
  for (const c of caseIds) {
    for (const results of Object.values(run.metrics[c] ?? {})) {
      for (const m of results) {
        const cur = meta.get(m.metric_id);
        if (!cur) {
          meta.set(m.metric_id, {
            metric_id: m.metric_id,
            dimension: m.dimension,
            tier: m.tier,
            method: m.method,
            higher_is_better: m.higher_is_better,
            versions: [m.metric_version],
          });
        } else if (!cur.versions.includes(m.metric_version)) {
          cur.versions.push(m.metric_version);
        }
      }
    }
  }
  return meta;
}

export function findMetric(
  run: Run,
  caseId: string,
  designer: string,
  metricId: string
): MetricResult | undefined {
  return run.metrics[caseId]?.[designer]?.find(m => m.metric_id === metricId);
}

/** Summary across the given cases, grouped by dimension (dimension order is stable). */
export function metricSummary(
  run: Run,
  caseIds: string[]
): { dimension: string; rows: MetricSummaryRow[] }[] {
  const meta = collectMeta(run, caseIds);
  const designers = run.config.designers;
  const rows: MetricSummaryRow[] = [...meta.values()].map(mm => {
    // Scope: cases where any designer has a record of this metric (request-specific metrics,
    // e.g. acceptance criteria, exist only for their own case).
    const scope = caseIds.filter(c => designers.some(d => findMetric(run, c, d, mm.metric_id)));
    const cells: Record<string, SummaryCell> = {};
    for (const d of designers) {
      const values: number[] = [];
      const other: SummaryCell['other'] = {};
      for (const c of scope) {
        const r = findMetric(run, c, d, mm.metric_id);
        if (r && r.status === 'computed' && r.value !== null) values.push(r.value);
        else {
          // computed-but-null is kept as 'computed' (rendered as "no value"), never as 0.
          const key = r ? r.status : 'absent';
          other[key] = (other[key] ?? 0) + 1;
        }
      }
      cells[d] = {
        mean: values.length ? values.reduce((a, b) => a + b, 0) / values.length : null,
        computed: values.length,
        total: scope.length,
        other,
      };
    }
    return { ...mm, cells };
  });
  return groupByDimension(rows);
}

export interface PerCaseRow extends MetricMeta {
  results: Record<string, MetricResult | undefined>;
}

export function perCaseMetrics(
  run: Run,
  caseId: string
): { dimension: string; rows: PerCaseRow[] }[] {
  const meta = collectMeta(run, [caseId]);
  const rows = [...meta.values()].map(mm => ({
    ...mm,
    results: Object.fromEntries(
      run.config.designers.map(d => [d, findMetric(run, caseId, d, mm.metric_id)])
    ),
  }));
  return groupByDimension(rows);
}

function groupByDimension<T extends { dimension: string }>(
  rows: T[]
): { dimension: string; rows: T[] }[] {
  return sortDimensions(rows.map(r => r.dimension)).map(dimension => ({
    dimension,
    rows: rows.filter(r => r.dimension === dimension),
  }));
}

export function isCostMetric(m: { metric_id: string; dimension: string }): boolean {
  return m.dimension === 'resource_use' && !m.metric_id.includes('wall_time');
}

export function isPerformanceMetric(m: { metric_id: string; dimension: string }): boolean {
  return m.dimension === 'researcher_efficiency' || m.metric_id.includes('wall_time');
}

export function isQualityMetric(m: { metric_id: string; dimension: string }): boolean {
  return !isCostMetric(m) && !isPerformanceMetric(m);
}

export function filterMetricGroups<T extends { metric_id: string; dimension: string }>(
  groups: { dimension: string; rows: T[] }[],
  keep: (row: T) => boolean
): { dimension: string; rows: T[] }[] {
  return groups.map(g => ({ ...g, rows: g.rows.filter(keep) })).filter(g => g.rows.length > 0);
}

// ---------------------------------------------------------------- aggregation
/** A combined score may be shown only if the run declares an explicit aggregation policy. */
export function explicitAggregation(run: Run): {
  policy: Record<string, unknown>;
  values: { case_id: string; designer: string; value: number | null; extra: unknown }[];
} | null {
  if (run.config.aggregation === null) return null;
  const values = Object.entries(run.aggregates).flatMap(([case_id, byDesigner]) =>
    Object.entries(byDesigner).map(([designer, agg]) => {
      const { value, ...extra } = agg;
      return { case_id, designer, value, extra };
    })
  );
  return { policy: run.config.aggregation, values };
}

// ---------------------------------------------------------------- variants
export function detectionPairs(run: Run): { case_id: string; designer: string; n: number }[] {
  return caseRows(run).flatMap(c =>
    Object.entries(run.detections[c.case_id] ?? {}).map(([designer, dets]) => ({
      case_id: c.case_id,
      designer,
      n: dets.length,
    }))
  );
}

export interface DetectionFilter {
  split: SplitFilter;
  relevantOnly: boolean;
}

export function filterDetections(dets: VariantDetection[], f: DetectionFilter): VariantDetection[] {
  return dets.filter(
    d => (f.split === 'all' || d.split === f.split) && (!f.relevantOnly || d.relevant)
  );
}

export function outcomeCounts(dets: VariantDetection[]): Partial<Record<VariantOutcome, number>> {
  const out: Partial<Record<VariantOutcome, number>> = {};
  for (const d of dets) out[d.outcome] = (out[d.outcome] ?? 0) + 1;
  return out;
}

/** Neutral/off-target controls (expected direction "none") and their false alarms. */
export function controlSummary(dets: VariantDetection[]): {
  controls: VariantDetection[];
  falseAlarms: number;
  withData: number;
} {
  const controls = dets.filter(d => d.expected_direction === 'none');
  return {
    controls,
    falseAlarms: controls.filter(d => d.outcome === 'false_alarm').length,
    withData: controls.filter(d => d.effect !== null).length,
  };
}

/** Symmetric effect-axis domain covering every CI, effect, and threshold (at least ±1). */
export function ciDomain(dets: VariantDetection[]): [number, number] {
  let m = 1;
  for (const d of dets) {
    for (const v of [d.effect, d.ci95?.[0], d.ci95?.[1], d.threshold]) {
      if (v !== null && v !== undefined && Number.isFinite(v)) m = Math.max(m, Math.abs(v));
    }
  }
  return [-m, m];
}

// ---------------------------------------------------------------- artifacts
export interface ArtifactRef {
  case_id: string;
  designer: string;
  path: string;
}

const ARTIFACT_PATH = /^artifacts\/([^/]+)\/([^/]+)\.json$/;

export function artifactRefs(run: Run): ArtifactRef[] {
  return run.outcomes.flatMap((o: DesignOutcome) => {
    const m = o.artifact_path ? ARTIFACT_PATH.exec(o.artifact_path) : null;
    return m && m[1] && m[2] ? [{ case_id: m[1], designer: m[2], path: o.artifact_path! }] : [];
  });
}

export function graderKindCounts(
  art: Artifact
): { kind: GraderKind; n: number; offline: boolean }[] {
  const counts = new Map<GraderKind, number>();
  for (const t of art.tasks) counts.set(t.grader.kind, (counts.get(t.grader.kind) ?? 0) + 1);
  return [...counts.entries()]
    .map(([kind, n]) => ({ kind, n, offline: OFFLINE_GRADER_KINDS.has(kind) }))
    .sort((a, b) => b.n - a.n);
}

export function excludedSummary(art: Artifact): {
  columns: string[];
  rows: Record<string, unknown>[];
  byReason: { reason: string; n: number }[];
} {
  const rows = art.selection?.excluded ?? [];
  const cols = new Set<string>();
  for (const r of rows) for (const k of Object.keys(r)) cols.add(k);
  const columns = [...cols].sort((a, b) =>
    a === 'reason' ? 1 : b === 'reason' ? -1 : a.localeCompare(b)
  );
  const reasons = new Map<string, number>();
  for (const r of rows) {
    const reason = typeof r.reason === 'string' ? r.reason : '(no reason recorded)';
    // Group "split mismatch: item=heldout case=dev" style reasons by their stem.
    const stem = reason.split(':')[0] ?? reason;
    reasons.set(stem, (reasons.get(stem) ?? 0) + 1);
  }
  return {
    columns,
    rows,
    byReason: [...reasons.entries()]
      .map(([reason, n]) => ({ reason, n }))
      .sort((a, b) => b.n - a.n),
  };
}
