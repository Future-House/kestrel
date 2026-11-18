import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { OutcomeBadge, SplitBadge } from '@/components/Badges';
import { CiPlot } from '@/components/CiPlot';
import { scale } from '@/components/ciScale';
import { MetricValue, SummaryValue } from '@/components/MetricValue';
import { ProvenanceBanner } from '@/components/ProvenanceBanner';
import type { MetricResult } from '@/data';

const base: MetricResult = {
  metric_id: 'm',
  metric_version: '1',
  dimension: 'integrity',
  tier: 'core',
  method: 'objective',
  status: 'computed',
  value: 0,
  higher_is_better: true,
  detail: '',
  evidence: {},
};

describe('MetricValue', () => {
  it('shows a computed zero as 0', () => {
    const { container } = render(<MetricValue result={base} />);
    expect(container.textContent).toBe('0');
  });

  it.each([
    ['not_applicable', 'n/a'],
    ['missing_label', 'awaiting label'],
    ['error', 'error'],
  ] as const)('renders %s distinctly and never as 0', (status, label) => {
    const { container } = render(
      <MetricValue result={{ ...base, status, value: null, detail: 'because' }} />
    );
    expect(screen.getByText(label)).toBeInTheDocument();
    expect(container.querySelector(`[data-status="${status}"]`)).not.toBeNull();
    expect(container.textContent).not.toMatch(/(^|\D)0(\D|$)/);
  });

  it('marks absent records and computed-without-value', () => {
    const { container, rerender } = render(<MetricValue result={undefined} />);
    expect(screen.getByText('no record')).toBeInTheDocument();
    rerender(<MetricValue result={{ ...base, value: null }} />);
    expect(container.textContent).toMatch(/no value/);
  });
});

describe('SummaryValue', () => {
  it('shows mean with n and lists non-computed statuses when nothing was computed', () => {
    const { rerender } = render(
      <SummaryValue cell={{ mean: 0.5, computed: 2, total: 3, other: { missing_label: 1 } }} />
    );
    expect(screen.getByText('0.5')).toBeInTheDocument();
    expect(screen.getByText('n=2/3')).toBeInTheDocument();
    expect(screen.getByText('awaiting label ×1')).toBeInTheDocument();
    rerender(
      <SummaryValue cell={{ mean: null, computed: 0, total: 6, other: { not_applicable: 6 } }} />
    );
    expect(screen.getByText('n/a ×6')).toBeInTheDocument();
    expect(screen.queryByText(/^0/)).toBeNull();
  });
});

describe('ProvenanceBanner', () => {
  it('is prominent for synthetic fixtures and generated data', () => {
    const { rerender } = render(<ProvenanceBanner provenance="synthetic_fixture" />);
    expect(screen.getByRole('region', { name: /provenance/i })).toHaveTextContent(
      /not research results/
    );
    rerender(<ProvenanceBanner provenance="generated" />);
    expect(screen.getByTestId('provenance-banner')).toHaveTextContent(/ground truth/);
  });
  it('is absent for real data', () => {
    render(<ProvenanceBanner provenance="public_dataset" />);
    expect(screen.queryByTestId('provenance-banner')).toBeNull();
  });
});

describe('badges', () => {
  it('spells out dev vs held-out', () => {
    render(
      <>
        <SplitBadge split="dev" what="case" />
        <SplitBadge split="heldout" what="variant" />
      </>
    );
    expect(screen.getByText('Dev')).toBeInTheDocument();
    expect(screen.getByText('Held-out')).toBeInTheDocument();
    expect(screen.getByText(/variant split/)).toBeInTheDocument();
  });
  it('labels outcomes in words', () => {
    render(<OutcomeBadge outcome="wrong_direction" />);
    expect(screen.getByText('wrong direction')).toBeInTheDocument();
  });
});

describe('CiPlot', () => {
  it('has a text alternative with effect and CI', () => {
    render(<CiPlot effect={-0.33} ci={[-0.67, 0]} threshold={0.1} domain={[-1, 1]} />);
    expect(screen.getByRole('img')).toHaveAccessibleName(
      'effect \u22120.33, 95% CI [\u22120.67, 0.00], threshold ±0.1'
    );
  });
  it('says when there is no estimate', () => {
    render(<CiPlot effect={null} ci={null} threshold={0.1} domain={[-1, 1]} />);
    expect(screen.getByRole('img')).toHaveAccessibleName('no effect estimate');
  });
  it('scales and clamps into the plot', () => {
    const x = scale([-1, 1], 112);
    expect(x(0)).toBe(56);
    expect(x(5)).toBe(x(1));
    expect(x(-1)).toBe(6);
  });
});
