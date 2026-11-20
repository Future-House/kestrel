import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { LoadErrorPanel } from '@/components/LoadErrorPanel';
import { DriftError, type RunSummary } from '@/data';
import { fixtureArtifact, fixtureRun } from '@/test/fixtures';
import { ArtifactView } from '@/screens/artifact/ArtifactScreen';
import { ExcludedView } from '@/screens/artifact/ExcludedView';
import { GapsAndReview } from '@/screens/artifact/GapsAndReview';
import { SourcesTable } from '@/screens/artifact/SourcesTable';
import {
  AggregationNotice,
  DesignerAvailabilityTable,
  InputsTable,
  MigrationNotice,
} from '@/screens/run/OverviewTab';
import { Caveats } from '@/screens/run/Caveats';
import { RunView } from '@/screens/run/RunScreen';
import { DetectionTable, VariantsTab } from '@/screens/run/VariantsTab';
import { RunsTable } from '@/screens/RunsList';

describe('RunView', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('shows the suite header', () => {
    render(<RunView run={fixtureRun()} tab="overview" path="fixture-run/run.json" />);
    expect(screen.queryByTestId('provenance-banner')).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: /Run fixture-run/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Export report.md' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Export table' })).toBeInTheDocument();
    expect(screen.queryByRole('combobox', { name: 'Table' })).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Integrity' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Researcher efficiency' })).toBeInTheDocument();
    expect(screen.queryByRole('tab', { name: 'report.md' })).not.toBeInTheDocument();
  });

  it('downloads report.md instead of opening it', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async () => new Response('# Report\n', { headers: { 'Content-Type': 'text/markdown' } })
      )
    );
    const create = vi.fn(() => 'blob:report');
    const revoke = vi.fn();
    vi.stubGlobal('URL', { createObjectURL: create, revokeObjectURL: revoke });
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    render(<RunView run={fixtureRun()} tab="overview" path="fixture-run/run.json" />);
    await userEvent.click(screen.getByRole('button', { name: 'Export report.md' }));
    expect(fetch).toHaveBeenCalledWith(
      '/api/runs/fixture-run/report',
      expect.objectContaining({ headers: expect.anything() })
    );
    expect(create).toHaveBeenCalled();
    expect(revoke).toHaveBeenCalledWith('blob:report');
  });
});

describe('DesignerAvailabilityTable', () => {
  it('lists unsupported designers with their reasons', () => {
    render(<DesignerAvailabilityTable run={fixtureRun()} />);
    const row = screen.getByText('autoscibench').closest('tr')!;
    expect(within(row).getByText(/unsupported 2/)).toBeInTheDocument();
    expect(within(row).getByText(/No public implementation found/)).toBeInTheDocument();
  });
});

describe('AggregationNotice', () => {
  it('shows no combined score without an explicit policy', () => {
    render(<AggregationNotice run={fixtureRun()} />);
    expect(screen.getByTestId('no-combined-score')).toHaveTextContent(/No combined score/);
  });
  it('shows the aggregate only with a policy', () => {
    const run = fixtureRun();
    run.config.aggregation = { name: 'weights-v1', weights: { 'integrity.schema_valid': 1 } };
    run.aggregates = {
      'dev-expdesign-controls': { 'kestrel-composer-v0': { value: 0.8, used: [], missing: [] } },
    };
    render(<AggregationNotice run={run} />);
    expect(screen.getByText('Explicit aggregation')).toBeInTheDocument();
    expect(screen.getByText('0.8')).toBeInTheDocument();
  });
});

describe('VariantsTab', () => {
  it('shows a 95% CI next to every effect, with variant split badges', () => {
    const run = fixtureRun();
    const dets = run.detections['dev-expdesign-controls']!['kestrel-composer-v0']!;
    render(<DetectionTable dets={dets} descriptions={{}} />);
    const rows = screen.getAllByRole('row').slice(1);
    expect(rows).toHaveLength(dets.length);
    for (const [i, row] of rows.entries()) {
      const d = dets[i]!;
      if (d.ci95) expect(within(row).getByText(/^\[.*\]$/)).toBeInTheDocument();
      else expect(within(row).getByText('no CI')).toBeInTheDocument();
      expect(within(row).getByText(d.split === 'dev' ? 'Dev' : 'Held-out')).toBeInTheDocument();
      expect(within(row).getByRole('img')).toBeInTheDocument();
    }
  });

  it('renders the tab with the controls summary', () => {
    render(<VariantsTab run={fixtureRun()} />);
    expect(screen.getByText('Neutral controls')).toBeInTheDocument();
    expect(screen.getByText(/among \d+ controls? with data/)).toBeInTheDocument();
  });
});

describe('artifact viewer', () => {
  it('shows tasks, banner, and semantic errors', () => {
    render(
      <ArtifactView art={fixtureArtifact()} path="p.json" semanticErrors={['t-1: dup']} runId="r" />
    );
    expect(screen.getByTestId('provenance-banner')).toBeInTheDocument();
    expect(screen.getByText('t-1: dup')).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: /Tasks \(6\)/ })).toBeInTheDocument();
  });

  it('flags unpinned and unlicensed sources instead of leaving blanks', () => {
    const src = fixtureArtifact().sources[0]!;
    render(
      <SourcesTable sources={[src, { ...src, source_id: 'x', revision: null, license: null }]} />
    );
    expect(screen.getByText('CC0-1.0')).toBeInTheDocument();
    expect(screen.getByText('not pinned')).toBeInTheDocument();
    expect(screen.getByText('license unknown')).toBeInTheDocument();
  });

  it('lists every excluded item with its reason', () => {
    const art = fixtureArtifact();
    render(<ExcludedView art={art} />);
    expect(screen.getAllByText(/split mismatch/).length).toBeGreaterThan(0);
    expect(screen.getAllByRole('row')).toHaveLength(art.selection!.excluded.length + 1);
  });

  it('does not equate no reported gaps with no gaps', () => {
    render(<GapsAndReview art={{ ...fixtureArtifact(), known_gaps: [] }} />);
    expect(screen.getByText(/not that there are no gaps/)).toBeInTheDocument();
    expect(screen.getByText(/No recipe recorded/)).toBeInTheDocument();
  });
});

describe('RunsTable', () => {
  it('lists broken runs with their error', () => {
    const ok: RunSummary = {
      run_id: 'a',
      error: null,
      schema_version: 'kestrel.bench_run/v2',
      created: '2026-01-01T00:00:00+00:00',
      suite_id: 's',
      suite_version: '1',
      provenance: 'synthetic_fixture',
      n_cases: 2,
      n_dev_cases: 1,
      n_heldout_cases: 1,
      designers: ['d'],
      has_aggregation: false,
    };
    const bad: RunSummary = { ...ok, run_id: 'b', error: 'unsupported run schema v1' };
    render(<RunsTable runs={[ok, bad]} />);
    expect(screen.getByRole('link', { name: 'a' })).toHaveAttribute('href', '#/runs/a');
    expect(screen.getByText('unsupported run schema v1')).toBeInTheDocument();
    expect(screen.getByText('none (by design)')).toBeInTheDocument();
  });
});

describe('LoadErrorPanel', () => {
  it('explains schema drift with file, versions, and issues', () => {
    const err = new DriftError('run.json', ['suite.provenance: Invalid option'], {
      file: 'r/run.json',
      foundVersion: 'kestrel.bench_run/v3',
      expectedVersions: ['kestrel.bench_run/v2'],
      detectedBy: 'ui',
    });
    render(<LoadErrorPanel error={err} />);
    expect(screen.getByRole('alert')).toHaveTextContent(/Schema mismatch in run.json/);
    expect(screen.getByText('suite.provenance: Invalid option')).toBeInTheDocument();
    expect(screen.getByText('kestrel.bench_run/v3')).toBeInTheDocument();
  });
});

describe('v3 run fields', () => {
  it('renders caveats from run.json', () => {
    const run = fixtureRun();
    render(<Caveats run={run} />);
    expect(run.caveats.length).toBeGreaterThan(0);
    expect(screen.getAllByRole('listitem')).toHaveLength(run.caveats.length);
    expect(screen.getByText(/not the Kestrel method/)).toBeInTheDocument();
  });

  it('says so when a run has no caveats', () => {
    render(<Caveats run={{ ...fixtureRun(), caveats: [] }} />);
    expect(screen.getByText('This run records no caveats.')).toBeInTheDocument();
  });

  it('lists input snapshots with hashes, and absent ones as not used', () => {
    const run = fixtureRun();
    render(<InputsTable run={run} />);
    expect(screen.getByText('inputs/suite.yaml')).toBeInTheDocument();
    expect(screen.getByText('metric profile').closest('tr')).toHaveTextContent('none used');
  });

  it('does not pretend a migrated run has inputs', () => {
    const run = { ...fixtureRun(), inputs: null, migrated_from: 'kestrel.bench_run/v2' };
    const { container } = render(
      <>
        <MigrationNotice run={run} />
        <InputsTable run={run} />
      </>
    );
    expect(screen.getByText('migrated from kestrel.bench_run/v2')).toBeInTheDocument();
    expect(container).toHaveTextContent(/predates input snapshots/);
  });
});
