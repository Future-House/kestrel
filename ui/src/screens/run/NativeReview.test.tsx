import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import { resetSessionCache } from '@/data/workspaceApi';
import { session } from '@/test/workspaceFixtures';
import { RunReviewScreen } from './RunReviewScreen';

const path = '/api/runs/local-run/expert-review';
const snapshot = {
  review_id: 'snapshot',
  rubric: {
    study_id: 'kestrel-default-review', version: 'lite-draft-v1', status: 'draft', approved_by: null,
    criteria: [{ id: 'quality', instructions: 'Assess the output.', scale_type: 'ordinal',
      scale: { '0': 'Unsupported', '1': 'Supported' }, allow_missing: true, allow_not_applicable: true }],
  },
  items: [{ id: 'I0001', kind: 'Final output', notes: [], preview: 'Answer preview', truncated: true,
    artifacts: [{ id: 1, label: 'Input data', available: true }, { id: 2, label: 'Report', available: false }] }],
};
const preview = {
  reviewer: 'Hidden scientist', review_date: '2026-03-01', rubric_status: 'draft', counts: { scored: 1 },
  confirmation: 'token', errors: [], changed_items: [], added_items: 0,
  rows: [{ item: 'I0001', criterion: 'quality', status: 'scored', raw_score: '1', comment: null,
    errors: [], item_id: 'stable-item', evidence_sha256: 'stable-evidence' }],
};
const trace = {
  schema_version: 'kestrel.run_review/v1', run_id: 'local-run', provenance: {}, links: [],
  nodes: [{ id: 'root', kind: 'run', label: 'Trace fixture', parent: null, metrics: [], usage: null,
    execution: null, score: null, status: null, evidence: [] }],
};

function expectHiddenMetadata(element: HTMLElement) {
  const view = within(element);
  expect(view.queryByLabelText(/Reviewer name or ID|Review date/)).not.toBeInTheDocument();
  expect(element).not.toHaveTextContent(/Hidden scientist|2026-03-01/);
}

function expectBefore(first: HTMLElement, second: HTMLElement) {
  expect(first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
}

afterEach(() => {
  resetSessionCache();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it('shows each Lite card’s saved scores and comment together before scoring, and captures the local date', async () => {
  vi.setSystemTime(new Date(2026, 2, 1, 23, 59));
  const cards = { ...snapshot,
    items: [...snapshot.items, { id: 'I0002', kind: 'Stage-final output', notes: [],
      preview: 'Stage evidence', truncated: false, artifacts: [] }],
  };
  let saved = false;
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === '/api/session') return Response.json(session());
    if (url.endsWith('/review')) return Response.json(trace);
    if (url === `${path}/native/rubrics`) return Response.json([{ study_id: 'study', version: 'v1' }]);
    if (url === `${path}/native/open`) {
      const body = JSON.parse(String(init?.body));
      return Response.json(body.rubric ? {
        ...snapshot, review_id: 'approved-snapshot', rubric: {
          ...snapshot.rubric, study_id: 'study', version: 'v1', status: 'approved', approved_by: 'Approver',
          criteria: snapshot.rubric.criteria.map(c => ({ ...c, allow_missing: false, allow_not_applicable: false })),
        },
      } : cards);
    }
    if (url === `${path}/native/snapshot/evidence/I0001`) {
      return Response.json({ output: '<script>Complete recorded answer</script>' });
    }
    if (url.endsWith('/entries/I0001')) return Response.json(url.includes('/snapshot/') && saved ? [{
      submission_id: 'revision-1', comment: 'Review note!', reviewer: 'Hidden scientist', review_date: '2026-03-01',
      rows: [{ criterion: 'quality', status: 'scored', raw_score: '1', comment: null }],
    }] : []);
    if (url.endsWith('/entries/I0002')) return Response.json([]);
    if (url === `${path}/native/preview`) return Response.json({ ...preview,
      item_comments: JSON.parse(String(init?.body)).item_comments,
    });
    if (url === `${path}/native/confirm`) {
      saved = true;
      return Response.json({ submission_id: 'revision-1' });
    }
    throw new Error(`Unexpected URL: ${url}`);
  });
  vi.stubGlobal('fetch', fetch);
  render(<RunReviewScreen runId="local-run" />);
  const user = userEvent.setup();
  await user.click(screen.getByRole('button', { name: 'Lite' }));
  expect(screen.queryByRole('region', { name: 'Trace table' })).not.toBeInTheDocument();
  const card = await screen.findByRole('article', { name: 'Evidence card' });
  const editor = within(card);
  const scoring = editor.getByRole('group', { name: 'Scoring' });
  expect(within(scoring).getByText('Built-in draft rubric')).toBeVisible();
  const question = within(scoring).getByRole('group', { name: 'quality (ordinal)' });
  expect(within(question).getByText('Assess the output.')).toBeVisible();
  const empty = await editor.findByText('Reviews (0)');
  expect(empty.closest('details')).not.toHaveAttribute('open');
  expectBefore(editor.getByText('Answer preview'), empty);
  expectBefore(empty, scoring);
  expectHiddenMetadata(card);
  expect(editor.getByText('Report: unavailable')).toBeVisible();
  expect(editor.getByRole('link', { name: 'Download Input data' })).toHaveAttribute('download');
  await user.click(editor.getByRole('button', { name: 'Show complete recorded evidence' }));
  expect(await editor.findByText(/Complete recorded answer/)).toHaveTextContent('<script>Complete recorded answer</script>');
  expect(document.querySelector('script')).toBeNull();
  expect(editor.getByRole('button', { name: 'Previous evidence' })).toBeDisabled();
  const score = within(question).getByRole('combobox', { name: 'Score' });
  expect(score).toHaveValue('');
  expect(within(score).queryByRole('option', { name: 'Select a score' })).not.toBeInTheDocument();
  expect(within(score).getAllByRole('option').map(option => option.textContent)).toEqual([
    '0 — Unsupported', '1 — Supported', 'Evidence missing or insufficient', 'Criterion does not apply',
  ]);
  await user.selectOptions(score, '1');
  await user.type(editor.getByLabelText('Evidence comment'), 'Review note');
  await user.click(editor.getByRole('button', { name: 'Next evidence' }));
  expect(editor.getByText('Stage evidence')).toBeVisible();
  expect(editor.getByRole('button', { name: 'Next evidence' })).toBeDisabled();
  const stageScore = editor.getByRole('combobox', { name: 'Score' });
  expect(stageScore).toHaveValue('');
  await user.selectOptions(stageScore, 'not_applicable');
  await user.click(editor.getByRole('button', { name: 'Clear score' }));
  expect(stageScore).toHaveFocus();
  expect(stageScore).toHaveValue('');
  expect(editor.getByRole('button', { name: 'Preview review' })).toBeDisabled();
  await user.selectOptions(stageScore, 'missing');
  await user.click(editor.getByRole('button', { name: 'Previous evidence' }));
  expect(editor.getByRole('combobox', { name: 'Score' })).toHaveValue('1');
  expect(editor.getByLabelText('Evidence comment')).toHaveValue('Review note');
  await user.click(editor.getByRole('button', { name: 'Preview review' }));
  const validation = await editor.findByRole('region', { name: 'Review validation preview' });
  expect(within(validation).getByText('Review note')).toBeVisible();
  expectHiddenMetadata(validation);
  expect(fetch.mock.calls.some(([url]) => url.endsWith('/confirm'))).toBe(false);
  await user.type(editor.getByLabelText('Evidence comment'), '!');
  expect(editor.queryByRole('button', { name: 'Save review' })).not.toBeInTheDocument();
  await user.click(editor.getByRole('button', { name: 'Preview review' }));
  vi.setSystemTime(new Date(2026, 2, 2, 0, 1));
  await user.click(await editor.findByRole('button', { name: 'Save review' }));
  expect(await editor.findByText('Submission revision-1 saved.')).toBeVisible();
  expect(fetch).toHaveBeenCalledWith(`${path}/native/confirm`, expect.objectContaining({
    body: JSON.stringify({ review_id: 'snapshot', review_date: '2026-03-01',
      item_comments: { I0001: 'Review note!' }, rows: [{ item: 'I0001', criterion: 'quality', score: '1' }],
      confirmation: 'token' }),
  }));
  const reviews = await editor.findByText('Reviews (1)');
  expect(reviews.closest('details')).not.toHaveAttribute('open');
  await user.click(reviews);
  const entry = editor.getByText('Review note!').closest('li')!;
  expect(entry).toHaveTextContent('quality: 1 (scored)');
  expectHiddenMetadata(entry);
  await user.click(editor.getByRole('button', { name: 'Next evidence' }));
  expect(await editor.findByText('Reviews (0)')).toBeVisible();
  expect(editor.queryByText('Review note!')).not.toBeInTheDocument();
  expect(editor.getByRole('combobox', { name: 'Score' })).toHaveValue('missing');
  await user.click(editor.getByText('Built-in draft rubric'));
  await user.selectOptions(editor.getByLabelText('Study rubric'), '["study","v1"]');
  await user.click(editor.getByRole('button', { name: 'Open new review' }));
  expect(await screen.findByText('Approved rubric · study / v1')).toBeVisible();
  const approvedScore = screen.getByRole('combobox', { name: 'Score' });
  expect(within(approvedScore).getAllByRole('option').map(option => option.textContent)).toEqual([
    '0 — Unsupported', '1 — Supported',
  ]);
});

it('opens a Verbose trace modal, retains per-card drafts, and saves only the current comment', async () => {
  vi.setSystemTime(new Date(2026, 2, 1, 12));
  const source = 'agent_runs/case/designer/reference.json#/results/0';
  const task = { ...trace.nodes[0]!, id: 'task', kind: 'task', label: 'Recorded task',
    parent: 'root', evidence: [source], activity: [{ kind: 'answer', text: 'Recorded output' }], history_trajectory_id: 'trajectory' };
  const next = { ...task, id: 'task-2', label: 'Next task', evidence: [source.replace(/0$/, '1')], history_trajectory_id: undefined };
  let saved = false;
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === '/api/session') return Response.json(session());
    if (url.endsWith('/review')) return Response.json({ ...trace, nodes: [...trace.nodes, task, next] });
    if (url.includes('/trajectory-history/trajectory?')) return Response.json({ offset: 0, next_offset: null,
      states: [{ index: 0, bytes: 10, preview: 'Saved state', truncated: false }],
    });
    if (url === `${path}/native/rubrics`) return Response.json([]);
    if (url === `${path}/native/open`) {
      return Response.json(JSON.parse(String(init?.body)).mode === 'lite' ? snapshot : {
        ...snapshot, review_id: 'verbose-snapshot',
        items: [
          ...snapshot.items,
          { ...snapshot.items[0], id: 'I0002', kind: 'Task trace',
            source: `local-run/${source}/response`, preview: 'Task trace preview' },
          { ...snapshot.items[0], id: 'I0003', kind: 'Task trace',
            source: `local-run/${next.evidence[0]}/response`, preview: 'Next task trace', truncated: false },
        ],
      });
    }
    if (url.endsWith('/entries/I0002')) return Response.json([
      { submission_id: 'prior', comment: 'Prior trace note', rows: [] },
      ...(saved ? [{ submission_id: 'new', comment: 'Trace comment', rows: [] }] : []),
    ]);
    if (url.includes('/entries/')) return Response.json([]);
    if (url.endsWith('/evidence/I0002')) return Response.json({ output: 'Complete task trace' });
    if (url === `${path}/native/preview`) return Response.json({ ...preview, rows: [], counts: {},
      item_comments: JSON.parse(String(init?.body)).item_comments,
    });
    if (url === `${path}/native/confirm`) {
      saved = true;
      return Response.json({ submission_id: 'new' });
    }
    if (url === `${path}/export`) return new Response('ZIP');
    throw new Error(`Unexpected URL: ${url}`);
  });
  vi.stubGlobal('fetch', fetch);
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL = vi.fn(() => 'blob:fixture');
    static revokeObjectURL = vi.fn();
  });
  const download = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  render(<RunReviewScreen runId="local-run" />);
  const user = userEvent.setup();
  expect(await screen.findByRole('region', { name: 'Trace table' })).toBeVisible();
  await user.click(screen.getByRole('button', { name: 'Lite' }));
  await user.type(await screen.findByLabelText('Evidence comment'), 'Still editing');
  await user.click(screen.getByRole('button', { name: 'Export' }));
  await waitFor(() => expect(download).toHaveBeenCalledTimes(1));
  await user.click(screen.getByRole('button', { name: 'Verbose' }));
  const table = await screen.findByRole('region', { name: 'Trace table' });
  await user.click(screen.getByRole('button', { name: 'Export' }));
  await waitFor(() => expect(download).toHaveBeenCalledTimes(2));
  const taskButton = screen.getByRole('button', { name: 'task: Recorded task' });
  await user.click(taskButton);
  const dialog = screen.getByRole('dialog', { name: 'task: Recorded task' });
  const modal = within(dialog);
  expect(table).toBeInTheDocument();
  expect(modal.getByText('Trace 2 of 3')).toBeVisible();
  expect(modal.getByText('Recorded output')).toBeVisible();
  const comments = await modal.findByText('Comments (1)');
  expect(comments.closest('details')).not.toHaveAttribute('open');
  expectBefore(modal.getByText('Task trace preview'), comments);
  expectBefore(comments, modal.getByLabelText('New comment'));
  await user.click(comments);
  expect(modal.getByText('Prior trace note')).toBeVisible();
  await user.click(modal.getByRole('button', { name: 'View saved history' }));
  await user.click(await modal.findByText('State 1 (10 bytes)'));
  expect(modal.getByText('Saved state')).toBeVisible();
  await user.click(modal.getByRole('button', { name: 'Show complete recorded evidence' }));
  expect(await modal.findByText(/Complete task trace/)).toBeVisible();
  expectHiddenMetadata(dialog);
  expect(modal.queryByRole('radio')).not.toBeInTheDocument();
  expect(dialog).not.toHaveTextContent(/rubric|score/i);
  await user.type(modal.getByLabelText('New comment'), 'Trace comment');
  await user.click(modal.getByRole('button', { name: 'Previous trace' }));
  expect(modal.getByText('No reviewable evidence matches this trace record.')).toBeVisible();
  expect(modal.queryByLabelText('New comment')).not.toBeInTheDocument();
  expect(modal.getByRole('button', { name: 'Previous trace' })).toBeDisabled();
  await user.click(modal.getByRole('button', { name: 'Next trace' }));
  await user.click(modal.getByRole('button', { name: 'Next trace' }));
  expect(screen.getByRole('dialog', { name: 'task: Next task' })).toBe(dialog);
  expect(await modal.findByText('Comments (0)')).toBeVisible();
  expect(modal.getByRole('button', { name: 'Next trace' })).toBeDisabled();
  await user.type(modal.getByLabelText('New comment'), 'Other draft');
  await user.click(modal.getByRole('button', { name: 'Previous trace' }));
  expect(modal.getByLabelText('New comment')).toHaveValue('Trace comment');
  await user.keyboard('{Escape}');
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(taskButton).toHaveFocus();
  await user.click(taskButton);
  const reopened = within(screen.getByRole('dialog', { name: 'task: Recorded task' }));
  expect(reopened.getByLabelText('New comment')).toHaveValue('Trace comment');
  await user.click(reopened.getByRole('button', { name: 'Preview comment' }));
  const validation = await reopened.findByRole('region', { name: 'Comment preview' });
  expectHiddenMetadata(validation);
  expect(validation).not.toHaveTextContent(/rubric|score/i);
  await user.click(within(validation).getByRole('button', { name: 'Save comment' }));
  expect(await reopened.findByText('Comments (2)')).toBeVisible();
  expect(fetch).toHaveBeenCalledWith(`${path}/native/confirm`, expect.objectContaining({
    body: JSON.stringify({ review_id: 'verbose-snapshot', review_date: '2026-03-01',
      item_comments: { I0002: 'Trace comment' }, rows: [], confirmation: 'token' }),
  }));
  await user.click(reopened.getByRole('button', { name: 'Next trace' }));
  expect(reopened.getByLabelText('New comment')).toHaveValue('Other draft');
  await user.click(reopened.getByRole('button', { name: 'Close' }));
  await user.click(screen.getByRole('button', { name: 'Lite' }));
  expect(screen.getByLabelText('Evidence comment')).toHaveValue('Still editing');
  await user.click(screen.getByRole('button', { name: 'Export' }));
  await waitFor(() => expect(download).toHaveBeenCalledTimes(3));
  expect(fetch.mock.calls.filter(([url]) => url === `${path}/export`)).toEqual(
    ['lite', 'verbose', 'lite'].map(mode => [`${path}/export`, expect.objectContaining({
      body: JSON.stringify({ mode }),
    })]),
  );
});

it('offers the enclosing message as evidence context without saving a tool-call comment against it', async () => {
  const source = 'capture/conversation.json#/messages/0';
  const message = { ...trace.nodes[0]!, id: 'message', kind: 'message', label: 'Assistant',
    parent: 'root', evidence: [`Kosmos/${source}`] };
  const call = { ...message, id: 'call', kind: 'tool_call', label: 'Tool', parent: 'message',
    evidence: [`Kosmos/${source}/tool_calls/0`] };
  const fetch = vi.fn(async (url: string) => {
    if (url === '/api/session') return Response.json(session());
    if (url.endsWith('/review')) return Response.json({ ...trace, nodes: [...trace.nodes, message, call] });
    if (url.endsWith('/native/open')) return Response.json({ ...snapshot, items: [{
      ...snapshot.items[0], source, kind: 'Trace message', preview: 'Message evidence',
    }] });
    if (url.endsWith('/evidence/I0001')) return Response.json({ output: 'Complete message evidence' });
    throw new Error(`Unexpected URL: ${url}`);
  });
  vi.stubGlobal('fetch', fetch);
  render(<RunReviewScreen runId="local-run" />);
  const user = userEvent.setup();
  await user.click(await screen.findByRole('button', { name: 'tool_call: Tool' }));
  const modal = within(screen.getByRole('dialog', { name: 'tool_call: Tool' }));
  expect(await modal.findByText('No reviewable evidence matches this trace record.')).toBeVisible();
  await user.click(modal.getByText('Trace message (context)'));
  await user.click(modal.getByRole('button', { name: 'Show complete recorded evidence' }));
  expect(await modal.findByText(/Complete message evidence/)).toBeVisible();
  expect(modal.queryByLabelText('New comment')).not.toBeInTheDocument();
  expect(fetch.mock.calls.some(([url]) => url.includes('/entries/'))).toBe(false);
});

it('keeps transfer controls and pane errors inline in the run header', async () => {
  let failReview = true;
  const fetch = vi.fn(async (url: string) => {
    if (url === '/api/session') return Response.json(session());
    if (url.endsWith('/review')) {
      if (failReview) throw new TypeError('Failed to fetch');
      return Response.json(trace);
    }
    if (url === `${path}/export`) throw new TypeError('Failed to fetch');
    if (url === `${path}/native/rubrics`) return Response.json([]);
    if (url === `${path}/native/open`) throw new TypeError('Failed to fetch');
    throw new Error(`Unexpected URL: ${url}`);
  });
  vi.stubGlobal('fetch', fetch);
  const { container } = render(<RunReviewScreen runId="local-run" />);
  const header = within(container.querySelector('header')!);
  expect(header.queryByRole('checkbox', { name: 'Include verbose' })).not.toBeInTheDocument();
  expect(header.getByRole('button', { name: 'Export' })).toBeInTheDocument();
  expect(header.getByRole('button', { name: 'Import' })).toBeInTheDocument();
  expect(header.getByRole('button', { name: 'Lite' })).toBeInTheDocument();
  expect(header.getByRole('button', { name: 'Verbose' })).toBeInTheDocument();

  const loadAlert = await header.findByRole('alert');
  expect(loadAlert).toHaveTextContent('Cannot reach the local Kestrel API');
  const user = userEvent.setup();
  failReview = false;
  await user.click(within(loadAlert).getByRole('button', { name: 'Retry' }));
  expect(await header.findByRole('heading', { name: 'Trace fixture' })).toBeInTheDocument();
  expect(header.queryByRole('alert')).not.toBeInTheDocument();

  await user.click(header.getByRole('button', { name: 'Export' }));
  const exportAlert = await header.findByRole('alert');
  expect(exportAlert).toHaveTextContent('Cannot reach the local Kestrel API');
  await user.click(within(exportAlert).getByRole('button', { name: 'Dismiss error' }));
  expect(header.queryByRole('alert')).not.toBeInTheDocument();

  await user.click(header.getByRole('button', { name: 'Lite' }));
  expect(await header.findByRole('alert')).toHaveTextContent('Cannot reach the local Kestrel API');
  expect(screen.getAllByRole('alert')).toHaveLength(1);
});
