import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { href, parseHash } from '@/app/routing';
import { UsageRun } from '@/screens/UsageScreen';
import type { HarvestUsage } from '@/data/usage';

afterEach(() => vi.unstubAllGlobals());

it('deep links nested harvest keys without treating them as route segments', () => {
  const route = { name: 'usage_run', kind: 'harvest', key: 'project/run-1' } as const;
  expect(parseHash(href(route))).toEqual(route);
});

it('shows missing cost separately from zero and labels shared model breakdowns', async () => {
  const key = 'project/run-1';
  const run: HarvestUsage = {
    key,
    run_id: 'run-1',
    project_id: 'project',
    pipeline: 'provider-job',
    session_id: 's1',
    status: 'incomplete',
    usage_status: 'completeness unknown',
    coverage: { known_usd: 0, with_cost: 1, executions: 1, conflicting_costs: 0 },
    usage_http: 200,
    foreign_excluded: 0,
    remainder: { input: null, output: null, usd: 12 },
    executions: [
      {
        execution_id: 'e1',
        association: 'usage membership',
        shared: true,
        input: null,
        output: 0,
        usd: 0,
        created_at: null,
        started_at: null,
        ended_at: null,
        metadata_file: null,
        parent_assertions: [],
        conflicts: [],
        by_model: [{ model: 'fixture-model', input: null, output: 0, usd: null }],
      },
    ],
  };
  const fetch = vi.fn(async () => Response.json(run));
  vi.stubGlobal('fetch', fetch);
  render(<UsageRun kind="harvest" runKey={key} />);
  const row = await screen.findByRole('row', { name: /e1 usage membership/ });
  expect(fetch).toHaveBeenCalledWith('/api/usage/harvest?key=project%2Frun-1', expect.anything());
  expect(within(row).getByText('Seen in multiple harvests')).toBeInTheDocument();
  expect(
    within(row)
      .getAllByRole('cell')
      .slice(2, 5)
      .map(cell => cell.textContent)
  ).toEqual(['not recorded', '0', '0']);
  fireEvent.click(within(row).getByText('Breakdown'));
  expect(within(row).getByText('fixture-model')).toBeInTheDocument();
  expect(screen.getByText('incomplete')).toBeInTheDocument();
  expect(screen.getByText(/not billed cost/)).toBeInTheDocument();
});
