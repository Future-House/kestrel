import { describe, expect, it } from 'vitest';
import { fixtureArtifact, fixtureRun } from '@/test/fixtures';
import {
  artifactRefs,
  casesInSplit,
  ciDomain,
  controlSummary,
  designerAvailability,
  excludedSummary,
  explicitAggregation,
  filterDetections,
  graderKindCounts,
  isCostMetric,
  isPerformanceMetric,
  isQualityMetric,
  metricSummary,
  perCaseMetrics,
} from './derive';
import type { MetricResult, Run, VariantDetection } from './schemas';

function metric(over: Partial<MetricResult>): MetricResult {
  return {
    metric_id: 'm.x',
    metric_version: '1',
    dimension: 'integrity',
    tier: 'core',
    method: 'objective',
    status: 'computed',
    value: 1,
    higher_is_better: true,
    detail: '',
    evidence: {},
    ...over,
  };
}

function withMetrics(run: Run, byCase: Record<string, Record<string, MetricResult[]>>): Run {
  return { ...run, metrics: byCase };
}

describe('designerAvailability', () => {
  it('lists every designer, unsupported ones with their reasons and cases', () => {
    const run = fixtureRun();
    const rows = designerAvailability(run);
    expect(rows.map(r => r.designer)).toEqual(run.config.designers);
    const llm = rows.find(r => r.designer === 'generic-llm')!;
    expect(llm.counts.unsupported).toBe(2);
    expect(llm.reasons[0]!.reason).toMatch(/LLM client/);
    expect(llm.reasons[0]!.cases).toHaveLength(2);
    expect(rows.find(r => r.designer === 'kestrel-composer-v0')!.reasons).toEqual([]);
  });

  it('records a placeholder when an unsupported outcome has no reason', () => {
    const run = fixtureRun();
    run.outcomes = run.outcomes.map(o => (o.status === 'unsupported' ? { ...o, reason: ' ' } : o));
    expect(designerAvailability(run)[2]!.reasons[0]!.reason).toBe('(no reason recorded)');
  });
});

describe('metricSummary', () => {
  const base = fixtureRun();
  const designers = base.config.designers;
  const run = withMetrics(
    { ...base, config: { ...base.config, designers: designers.slice(0, 2) } },
    {
      'dev-expdesign-controls': {
        [designers[0]!]: [metric({ value: 0.5 })],
        [designers[1]!]: [metric({ status: 'not_applicable', value: null })],
      },
      'heldout-tooluse-gene': {
        [designers[0]!]: [metric({ value: 1 })],
        [designers[1]!]: [metric({ status: 'missing_label', value: null })],
      },
    }
  );

  it('averages only computed values and never turns n/a into 0', () => {
    const [group] = metricSummary(run, casesInSplit(run, 'all'));
    const row = group!.rows[0]!;
    expect(row.cells[designers[0]!]).toMatchObject({ mean: 0.75, computed: 2, total: 2 });
    expect(row.cells[designers[1]!]).toEqual({
      mean: null,
      computed: 0,
      total: 2,
      other: { not_applicable: 1, missing_label: 1 },
    });
  });

  it('separates dev from held-out', () => {
    const [dev] = metricSummary(run, casesInSplit(run, 'dev'));
    expect(dev!.rows[0]!.cells[designers[0]!]).toMatchObject({ mean: 0.5, total: 1 });
  });

  it('scopes case-specific metrics to the cases that evaluated them', () => {
    const r = withMetrics(run, {
      'dev-expdesign-controls': { [designers[0]!]: [metric({ metric_id: 'accept.ac-1' })] },
      'heldout-tooluse-gene': { [designers[0]!]: [metric({ metric_id: 'other' })] },
    });
    const rows = metricSummary(r, casesInSplit(r, 'all')).flatMap(g => g.rows);
    const ac = rows.find(x => x.metric_id === 'accept.ac-1')!;
    expect(ac.cells[designers[0]!]).toMatchObject({ computed: 1, total: 1 });
    expect(ac.cells[designers[1]!]).toMatchObject({ mean: null, other: { absent: 1 } });
  });

  it('keeps computed-without-value distinct', () => {
    const r = withMetrics(run, {
      'dev-expdesign-controls': { [designers[0]!]: [metric({ value: null })] },
    });
    const [g] = metricSummary(r, ['dev-expdesign-controls']);
    expect(g!.rows[0]!.cells[designers[0]!]).toMatchObject({ mean: null, other: { computed: 1 } });
  });

  it('orders known dimensions first and flags version mismatches', () => {
    const r = withMetrics(run, {
      'dev-expdesign-controls': {
        [designers[0]!]: [
          metric({ dimension: 'zz_new' }),
          metric({ metric_id: 'c', dimension: 'construct_validity' }),
        ],
      },
      'heldout-tooluse-gene': {
        [designers[0]!]: [metric({ metric_version: '2', dimension: 'zz_new' })],
      },
    });
    const groups = metricSummary(r, casesInSplit(r, 'all'));
    expect(groups.map(g => g.dimension)).toEqual(['construct_validity', 'zz_new']);
    expect(groups[1]!.rows[0]!.versions).toEqual(['1', '2']);
  });
});

describe('perCaseMetrics', () => {
  it('returns raw results per designer, undefined where absent', () => {
    const run = fixtureRun();
    const groups = perCaseMetrics(run, 'dev-expdesign-controls');
    const row = groups.flatMap(g => g.rows).find(r => r.metric_id === 'integrity.schema_valid')!;
    expect(row.results['kestrel-composer-v0']!.status).toBe('computed');
    expect(row.results['generic-llm']!.status).toBe('not_applicable');
  });
});

describe('explicitAggregation', () => {
  it('is null without a declared policy (no combined score)', () => {
    expect(explicitAggregation(fixtureRun())).toBeNull();
  });
  it('exposes values only with a policy', () => {
    const run = fixtureRun();
    run.config.aggregation = { name: 'p', weights: { a: 1 } };
    run.aggregates = { c: { d: { value: 0.4, used: ['a'], missing: [] } } };
    expect(explicitAggregation(run)!.values).toEqual([
      { case_id: 'c', designer: 'd', value: 0.4, extra: { used: ['a'], missing: [] } },
    ]);
  });
});

describe('detections', () => {
  const run = fixtureRun();
  const dets = run.detections['dev-expdesign-controls']!['kestrel-composer-v0']!;

  it('filters by variant split and relevance', () => {
    const held = filterDetections(dets, { split: 'heldout', relevantOnly: false });
    expect(held.length).toBeGreaterThan(0);
    expect(held.every(d => d.split === 'heldout')).toBe(true);
    expect(
      filterDetections(dets, { split: 'all', relevantOnly: true }).every(d => d.relevant)
    ).toBe(true);
  });

  it('summarizes neutral controls', () => {
    const s = controlSummary(dets);
    expect(s.controls.every(d => d.expected_direction === 'none')).toBe(true);
    expect(s.falseAlarms).toBe(s.controls.filter(d => d.outcome === 'false_alarm').length);
  });

  it('builds a symmetric domain covering all CIs', () => {
    const d = { ...dets[0]!, ci95: [-1.5, 0.2] as [number, number] } satisfies VariantDetection;
    expect(ciDomain([d])).toEqual([-1.5, 1.5]);
    expect(ciDomain([])).toEqual([-1, 1]);
  });
});

describe('artifacts', () => {
  it('derives refs from outcome artifact paths', () => {
    const refs = artifactRefs(fixtureRun());
    expect(refs).toContainEqual({
      case_id: 'dev-expdesign-controls',
      designer: 'expert-import',
      path: 'artifacts/dev-expdesign-controls/expert-import.json',
    });
  });

  it('counts grader kinds and offline-gradability', () => {
    const counts = graderKindCounts(fixtureArtifact());
    expect(counts.reduce((a, c) => a + c.n, 0)).toBe(fixtureArtifact().tasks.length);
    expect(counts.every(c => c.offline)).toBe(true);
  });

  it('keeps every excluded item and groups reasons', () => {
    const s = excludedSummary(fixtureArtifact());
    expect(s.rows).toHaveLength(fixtureArtifact().selection!.excluded.length);
    expect(s.columns.at(-1)).toBe('reason');
    expect(s.byReason.find(r => r.reason === 'split mismatch')!.n).toBeGreaterThan(0);
  });
});

describe('metric kinds', () => {
  it('puts AUT cost in cost and wall time in performance', () => {
    expect(isCostMetric({ metric_id: 'aut.cost', dimension: 'resource_use' })).toBe(true);
    expect(isPerformanceMetric({ metric_id: 'aut.wall_time_s', dimension: 'resource_use' })).toBe(
      true
    );
    expect(isQualityMetric({ metric_id: 'integrity.schema_valid', dimension: 'integrity' })).toBe(
      true
    );
  });
});
