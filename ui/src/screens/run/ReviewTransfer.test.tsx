import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import { resetSessionCache } from '@/data/workspaceApi';
import { session } from '@/test/workspaceFixtures';
import { ReviewTransfer } from './ReviewTransfer';

const path = '/api/runs/batch%3Astudy%3Aresult/expert-review';
const token = 'preview-token';

const preview = {
  reviewer: 'Scientist', review_date: '2026-03-01', rubric_status: 'draft', counts: { error: 1 },
  changed_items: [], added_items: 0, errors: [],
  rows: [{ item: 'I0001', criterion: 'quality', status: 'error', raw_score: '9',
    comment: 'Read the linked report', errors: ['Score is not allowed.'] }],
};

afterEach(() => {
  resetSessionCache();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it('opens the file picker and previews inline before saving', async () => {
  let valid = false;
  const fetch = vi.fn(async (url: string) => {
    if (url === '/api/session') return Response.json(session());
    if (url === `${path}/preview`) return Response.json(valid
      ? { ...preview, confirmation: token }
      : { ...preview, errors: ['Source evidence changed.'], changed_items: ['I0001'] });
    if (url === `${path}/confirm`) return Response.json({ submission_id: 'review-1' });
    throw new Error(`Unexpected URL: ${url}`);
  });
  vi.stubGlobal('fetch', fetch);
  render(<ReviewTransfer runId="batch:study:result" />);
  const user = userEvent.setup();
  const picker = screen.getByLabelText('Import workbook');
  const click = vi.spyOn(picker, 'click');
  await user.click(screen.getByRole('button', { name: 'Import' }));
  expect(click).toHaveBeenCalledOnce();
  const file = new File(['xlsx'], 'review.xlsx');
  await user.upload(picker, file);
  const panel = within(await screen.findByRole('region', { name: 'Import preview' }));
  expect(panel.getByRole('alert')).toHaveTextContent('Source evidence changed.');
  expect(panel.getByRole('button', { name: 'Confirm import' })).toBeDisabled();
  expect(panel.getByText(/Changed or removed: I0001/)).toBeVisible();
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  valid = true;
  await user.upload(picker, file);
  const next = within(await screen.findByRole('region', { name: 'Import preview' }));
  expect(next.getByText(/Score is not allowed/)).toBeVisible();
  expect(fetch.mock.calls.filter(([url]) => url.endsWith('/confirm'))).toHaveLength(0);
  await user.click(next.getByRole('button', { name: 'Confirm import' }));
  expect(await screen.findByRole('status')).toHaveTextContent('Submission review-1 saved.');
  expect(fetch).toHaveBeenCalledWith(`${path}/confirm`, expect.objectContaining({
    body: JSON.stringify({ workbook: 'eGxzeA==', confirmation: token }),
  }));
});

it('exports one workbook in the requested mode', async () => {
  const fetch = vi.fn(async (url: string) => {
    if (url === '/api/session') return Response.json(session());
    if (url === `${path}/export`) return new Response('ZIP', {
      headers: { 'Content-Disposition': 'attachment; filename="review-abc.zip"' },
    });
    throw new Error(`Unexpected URL: ${url}`);
  });
  vi.stubGlobal('fetch', fetch);
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL = vi.fn(() => 'blob:fixture');
    static revokeObjectURL = vi.fn();
  });
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    expect(this.download).toBe('review-abc.zip');
  });
  const { rerender } = render(<ReviewTransfer runId="batch:study:result" mode="lite" />);
  const user = userEvent.setup();
  const button = screen.getByRole('button', { name: 'Export' });
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  await user.click(button);
  await waitFor(() => expect(click).toHaveBeenCalledOnce());
  expect(fetch).toHaveBeenCalledWith(`${path}/export`, expect.objectContaining({
    headers: expect.objectContaining({ 'X-Kestrel-Token': session().csrf_token }),
    body: JSON.stringify({ mode: 'lite' }),
  }));
  rerender(<ReviewTransfer runId="batch:study:result" mode="verbose" />);
  await user.click(button);
  await waitFor(() => expect(click).toHaveBeenCalledTimes(2));
  expect(fetch).toHaveBeenLastCalledWith(`${path}/export`, expect.objectContaining({
    body: JSON.stringify({ mode: 'verbose' }),
  }));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});
