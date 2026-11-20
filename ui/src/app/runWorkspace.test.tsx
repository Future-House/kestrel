import { useState, type ReactNode } from 'react';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { ThemeProvider } from '@feathers/components/theme-provider';
import { App } from './App';
import { SessionCtx } from './sessionContext';
import { rawRun } from '@/test/fixtures';
import { session } from '@/test/workspaceFixtures';

vi.mock('@/components/chat/ChatPanel', () => ({
  ChatPanel: function TestChat() {
    const [text, setText] = useState('');
    return (
      <input aria-label="Conversation draft" value={text} onChange={e => setText(e.target.value)} />
    );
  },
  ChatSessionProvider: ({ children }: { children: ReactNode }) => children,
  ChatToolbar: () => null,
  useChatSession: () => ({
    caps: null,
    capsError: null,
    session: null,
    state: { items: [], lastSeq: -1, busy: false },
    starting: false,
    error: null,
    streamProblem: null,
    start: async () => {},
    send: async () => {},
    respond: async () => {},
    cancel: async () => {},
    reset: () => {},
  }),
}));

vi.mock('./events', () => ({
  EventsProvider: ({ children }: { children: React.ReactNode }) => children,
}));

// Vitest otherwise resolves the server/edge entry, which omits browser layout effects.
vi.mock('react-resizable-panels', () =>
  vi.importActual(
    '../../node_modules/react-resizable-panels/dist/react-resizable-panels.browser.development.js'
  )
);

beforeEach(() => {
  const storage = new Map<string, string>();
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => storage.set(key, value),
  });
});

afterEach(() => {
  window.history.replaceState(null, '', '/');
  vi.unstubAllGlobals();
});

it('waits for the session before rendering chat', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ runs: [] })));
  const tree = (state: React.ComponentProps<typeof SessionCtx.Provider>['value']) => (
    <ThemeProvider>
      <SessionCtx.Provider value={state}><App /></SessionCtx.Provider>
    </ThemeProvider>
  );
  const { rerender } = render(tree({ status: 'loading' }));
  expect(screen.queryByLabelText('Conversation draft')).not.toBeInTheDocument();
  expect(screen.getByText('Loading session…')).toBeInTheDocument();
  rerender(tree({ status: 'ok', session: session() }));
  expect(screen.getByLabelText('Conversation draft')).toBeInTheDocument();
});

it('waits for review data before showing the run title and trace', async () => {
  window.history.replaceState(null, '', '#/runs/raw-id');
  let resolveReview!: (response: Response) => void;
  vi.stubGlobal('fetch', vi.fn((url: string) => {
    if (url.endsWith('/review')) return new Promise<Response>(resolve => { resolveReview = resolve; });
    return Promise.resolve(Response.json({ runs: [] }));
  }));
  render(<ThemeProvider><SessionCtx.Provider value={{ status: 'ok', session: session() }}><App /></SessionCtx.Provider></ThemeProvider>);
  expect(screen.queryByRole('heading', { name: 'raw-id' })).not.toBeInTheDocument();
  expect(screen.queryByRole('region', { name: 'Trace table' })).not.toBeInTheDocument();
  await act(async () => resolveReview(Response.json({
    schema_version: 'kestrel.run_review/v1', run_id: 'raw-id', provenance: {}, links: [],
    nodes: [{ id: 'root', kind: 'run', label: 'Readable title', parent: null, metrics: [], usage: null,
      execution: null, score: null, status: null, evidence: [] }],
  })));
  expect(await screen.findByRole('heading', { name: 'Readable title' })).toBeInTheDocument();
  expect(screen.getByRole('region', { name: 'Trace table' })).toBeInTheDocument();
});

it('opens the active run’s nested folders on a refreshed deep link', async () => {
  window.history.replaceState(null, '', '#/runs/grouped');
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.endsWith('/review')) return new Promise<Response>(() => {});
    return Response.json({ runs: [{ run_id: 'grouped', label: 'grouped', kind: 'benchmark', group: 'outer/inner' }] });
  }));
  render(<ThemeProvider><SessionCtx.Provider value={{ status: 'ok', session: session() }}><App /></SessionCtx.Provider></ThemeProvider>);
  const link = await screen.findByRole('link', { name: 'grouped' });
  expect(link).toHaveAttribute('aria-current', 'page');
  expect(screen.getByText('outer').closest('details')).toHaveAttribute('open');
  expect(screen.getByText('inner').closest('details')).toHaveAttribute('open');
});

it('keeps one chat and selection while navigating runs and switching visualizations', async () => {
  window.history.replaceState(null, '', '#/');
  const execution = {
    association: 'session',
    shared: false,
    created_at: null,
    started_at: null,
    ended_at: null,
    metadata_file: null,
    parent_assertions: [],
    conflicts: [],
    by_model: [],
    input: null,
    output: null,
  };
  const row = {
    kind: 'run',
    parent: null,
    metrics: [],
    usage: null,
    execution: null,
    score: null,
    status: null,
    evidence: ['run.json'],
  };
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      const runId = decodeURIComponent(url).includes('/batch:offline:second/')
        ? 'batch:offline:second'
        : 'first';
      if (url.endsWith('/review')) {
        return Response.json({
          schema_version: 'kestrel.run_review/v1',
          run_id: runId,
          provenance: { suite: 'Recorded suite' },
          nodes: [
            {
              ...row,
              id: 'root',
              label: runId === 'first' ? 'first' : 'second',
              execution: { ...execution, execution_id: 'session', usd: 9 },
            },
            {
              ...row,
              kind: 'task',
              id: 'task',
              parent: 'root',
              label: 'Recorded task',
              evidence: ['result.json#/results/0'],
              execution: { ...execution, execution_id: 'task', usd: 3, input: 4 },
              score: runId === 'first' ? 0 : 0.1234,
              activity: [
                {
                  kind: 'answer',
                  text: runId === 'first' ? 'First agent answer' : 'Second agent answer',
                },
              ],
            },
          ],
          links: [{ from: 'root', to: 'task', kind: 'Kestrel record', evidence: 'result.json' }],
        });
      }
      if (url.includes('/api/runs/') && !url.includes('/review')) {
        return Response.json({
          api_version: 'kestrel.api/v1',
          path: `${runId}/run.json`,
          run: rawRun(),
        });
      }
      return Response.json({
        runs: [
          { run_id: 'first', label: 'first', kind: 'benchmark' },
          {
            run_id: 'batch:offline:second',
            label: 'second',
            kind: 'batch result',
            group: 'offline/case-a',
          },
        ],
      });
    })
  );
  render(
    <ThemeProvider>
      <SessionCtx.Provider value={{ status: 'ok', session: session() }}>
        <App />
      </SessionCtx.Provider>
    </ThemeProvider>
  );
  const user = userEvent.setup();
  expect(
    screen.getByRole('heading', { name: `Chat / ${session().workspace}` })
  ).toBeInTheDocument();
  const draft = screen.getByRole('textbox', { name: 'Conversation draft' });
  draft.focus();
  await user.keyboard('draft stays here');
  expect(draft).toHaveValue('draft stays here');
  const center = screen.getByRole('main');
  expect(within(center).getByText('Select a run from the Runs pane.')).toBeInTheDocument();
  expect(within(center).queryByRole('table')).not.toBeInTheDocument();
  const inspector = screen.getByRole('complementary', { name: 'Runs' });
  expect(within(inspector).queryByText(/Same view from the CLI/)).not.toBeInTheDocument();
  await user.click(await within(inspector).findByRole('link', { name: 'first' }));
  const task = await within(center).findByRole('button', { name: 'task: Recorded task' });
  expect(within(center).getByLabelText('Trace records').className).toMatch(/overflow-auto/);
  const group = document.querySelector('[data-slot="resizable-panel-group"]');
  expect(group).toHaveClass('min-w-0', 'overflow-hidden');
  expect(group).not.toHaveStyle({ overflow: 'visible' });
  expect(within(inspector).getByRole('button', { name: 'Hide runs pane' })).toBeInTheDocument();
  expect(screen.queryByRole('dialog', { name: /Recorded task/ })).not.toBeInTheDocument();
  await user.click(task);
  const record = screen.getByRole('dialog', { name: /task: Recorded task/ });
  expect(within(record).getByText('First agent answer')).toBeVisible();
  expect(within(record).queryByText('result.json#/results/0')).not.toBeInTheDocument();
  expect(within(center).queryByText('Recorded suite')).not.toBeInTheDocument();
  expect(task).toHaveAttribute('aria-pressed', 'true');
  const taskRow = task.closest('tr')!;
  expect(within(taskRow).getByTitle('Task grade').style.boxShadow).toContain('inset');
  expect(within(taskRow).getByTitle('Output tokens').style.boxShadow).toBe('');
  expect(record).toHaveTextContent('Agent answer');
  await user.click(within(record).getByRole('button', { name: 'Close' }));
  expect(screen.queryByRole('dialog', { name: /Recorded task/ })).not.toBeInTheDocument();
  await user.click(within(center).getByRole('button', { name: 'Run details' }));
  const details = screen.getByRole('dialog', { name: 'Run details' });
  expect(within(details).getByText('Recorded suite')).toBeInTheDocument();
  expect(within(details).queryByText('result.json#/results/0')).not.toBeInTheDocument();
  expect(
    within(details).queryByRole('link', { name: 'Detailed evaluation' })
  ).not.toBeInTheDocument();
  expect(within(inspector).queryByText('result.json#/results/0')).not.toBeInTheDocument();
  expect(within(inspector).queryByText('Recorded suite')).not.toBeInTheDocument();
  expect(within(center).queryByRole('button', { name: 'Metrics' })).not.toBeInTheDocument();
  expect(within(center).queryByLabelText('Color by')).not.toBeInTheDocument();
  expect(within(center).queryByRole('group', { name: /Fixed scale/ })).not.toBeInTheDocument();
  const runLabel = within(center).getByRole('button', { name: 'run: first' });
  const runRow = runLabel.parentElement;
  const runCells = within(runLabel.closest('tr')!);
  expect(runCells.getByTitle('Provider-reported LLM cost (USD)')).toHaveTextContent(/^9$/);
  expect(runCells.getByTitle('Input tokens')).toHaveTextContent('not recorded');
  expect(within(taskRow).getByTitle('Input tokens')).toHaveTextContent(/^4$/);
  const taskRowLabel = within(center).getByRole('button', { name: 'task: Recorded task' });
  expect(runRow?.style.paddingLeft).toBe('0rem');
  expect(taskRowLabel.parentElement?.style.paddingLeft).toBe('1.75rem');
  expect(within(center).getByRole('button', { name: 'Collapse run: first' })).toHaveTextContent(
    '−'
  );
  await user.click(within(center).getByRole('button', { name: 'Collapse run: first' }));
  expect(within(center).queryByRole('button', { name: 'task: Recorded task' })).toBeNull();
  expect(within(center).getByRole('button', { name: 'Expand run: first' })).toHaveTextContent('+');
  expect(within(center).getByRole('button', { name: 'Expand run: first' })).not.toHaveTextContent(
    /\d/
  );
  await user.click(within(center).getByRole('button', { name: 'Expand run: first' }));
  expect(within(center).getByRole('button', { name: 'task: Recorded task' })).toBeInTheDocument();
  const create = vi.fn((_blob: { parts: BlobPart[] }) => 'blob:trace');
  const revoke = vi.fn();
  vi.stubGlobal('URL', { createObjectURL: create, revokeObjectURL: revoke });
  vi.stubGlobal(
    'Blob',
    class {
      constructor(
        public parts: BlobPart[],
        public options?: BlobPropertyBag
      ) {}
    }
  );
  const saveClick = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  await user.click(within(center).getByRole('button', { name: 'Export table' }));
  const csv = create.mock.calls[0]![0];
  expect(String(csv.parts[0])).toMatch(/Record,Status,Task grade/);
  expect(revoke).toHaveBeenCalledWith('blob:trace');
  saveClick.mockRestore();
  const folder = within(inspector).getByText('offline');
  expect(folder.closest('details')).not.toHaveAttribute('open');
  await user.click(folder);
  const nestedFolder = within(inspector).getByText('case-a');
  expect(nestedFolder.closest('details')).not.toHaveAttribute('open');
  await user.click(nestedFolder);
  const groupedRun = within(inspector).getByRole('link', { name: 'second' });
  await user.click(groupedRun);
  const graph = await within(center).findByRole('region', { name: 'Trace table' });
  expect(within(graph).getByRole('button', { name: 'run: second' })).toBeInTheDocument();
  const secondTask = within(graph).getByRole('button', { name: 'task: Recorded task' });
  await user.click(secondTask);
  const secondRecord = screen.getByRole('dialog', { name: /task: Recorded task/ });
  expect(secondRecord).toHaveTextContent('Second agent answer');
  await user.click(within(secondRecord).getByRole('button', { name: 'Close' }));
  expect(within(center).queryByRole('button', { name: 'Metrics' })).not.toBeInTheDocument();
  expect(groupedRun).toHaveAttribute('aria-current', 'page');
  await user.click(nestedFolder);
  expect(nestedFolder.closest('details')).not.toHaveAttribute('open');
  expect(folder.closest('details')).toHaveAttribute('open');
  expect(draft).toHaveValue('draft stays here');
});

it('does not let a wide trace table push the runs pane past the app chrome', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ runs: [] })));
  render(
    <ThemeProvider>
      <App />
    </ThemeProvider>
  );
  await screen.findByText('No runs in the server’s configured folders.');
  const group = document.querySelector('[data-slot="resizable-panel-group"]');
  expect(group?.parentElement).toHaveClass('min-w-0', 'overflow-hidden');
  expect(group).toHaveClass('min-w-0', 'overflow-hidden');
  expect((group as HTMLElement).style.overflow).not.toBe('visible');
  expect(screen.getByRole('button', { name: 'Hide runs pane' })).toBeVisible();
});

it('gives space back to the center when either side collapses and takes it back on resize', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => Response.json({ runs: [] }))
  );
  render(
    <ThemeProvider>
      <App />
    </ThemeProvider>
  );
  await screen.findByText('No runs in the server’s configured folders.');
  const user = userEvent.setup();
  const panel = (id: string) =>
    document.querySelector<HTMLElement>(`[data-panel-id="${id}"]`)!.style;
  const size = (id: string) => Number(panel(id).flexGrow);
  const start = size('run-center');
  const right = size('run-inspector');
  await user.click(screen.getByRole('button', { name: 'Hide agent chat' }));
  expect(size('agent-chat')).toBe(0);
  expect(size('run-inspector')).toBe(right);
  expect(size('run-center')).toBeGreaterThan(start);
  await user.click(screen.getByRole('button', { name: 'Hide runs pane' }));
  expect(size('run-center')).toBe(100);
  await user.click(screen.getByRole('button', { name: 'Show agent chat' }));
  const restored = size('run-center');
  screen.getByRole('separator', { name: 'Resize agent chat' }).focus();
  await user.keyboard('{ArrowRight}');
  await waitFor(() => expect(size('run-center')).toBeLessThan(restored));
  expect(size('run-inspector')).toBe(0);
  expect(panel('agent-chat').position).not.toBe('absolute');
  await user.click(screen.getByRole('button', { name: 'Show runs pane' }));
  const left = size('agent-chat');
  const beforeRightResize = size('run-center');
  screen.getByRole('separator', { name: 'Resize runs pane' }).focus();
  await user.keyboard('{ArrowRight}');
  expect(size('agent-chat')).toBe(left);
  expect(size('run-center')).toBeGreaterThan(beforeRightResize);
  expect(panel('run-inspector').position).not.toBe('absolute');
});
