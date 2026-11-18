import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { StaticSession } from '@/app/session';
import { EventStore } from '@/app/eventStore';
import { DiffView } from '@/components/DiffView';
import { LoadErrorPanel } from '@/components/LoadErrorPanel';
import {
  AgentSpec,
  DriftError,
  RequestHeadline,
  resetSessionCache,
  type Job,
  type Preflight,
} from '@/data';
import { session, variantView } from '@/test/workspaceFixtures';
import { AgentSpecView, DocView_, RequestView } from './DocScreen';
import { JobView } from './JobScreen';
import { LaunchView } from './LaunchScreen';
import { latestPerPath } from './recent';
import { VariantPanelView } from './VariantPanel';
import { WorkspaceView } from './WorkspaceHome';

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

function mockApi(handler: (url: string, init?: RequestInit) => Response) {
  const f = vi.fn(async (url: string | URL | Request, init?: RequestInit) =>
    String(url) === '/api/session' ? json(session()) : handler(String(url), init)
  );
  vi.stubGlobal('fetch', f);
  return f;
}
afterEach(() => {
  vi.unstubAllGlobals();
  resetSessionCache();
});

const withSession = (ui: React.ReactNode, over = {}) =>
  render(<StaticSession session={session(over)}>{ui}</StaticSession>);

describe('VariantPanel', () => {
  it('shows kind, effect, split, targets, status and flags held-out as hidden from designers', () => {
    withSession(<VariantPanelView view={variantView()} onChanged={() => {}} />);
    const table = screen.getByRole('table', { name: 'Variants' });
    const held = within(table).getByText('v-held').closest('tr')!;
    expect(within(held).getByText('hidden from designers')).toBeInTheDocument();
    expect(within(held).getByText('Held-out')).toBeInTheDocument();
    expect(within(held).getByText('ablated')).toBeInTheDocument();
    expect(within(held).getByText('degrade')).toBeInTheDocument();
    expect(within(held).getAllByText('cap_a')).toHaveLength(2); // expected capability and targets
    const ok = within(table).getByText('v-ok').closest('tr')!;
    expect(within(ok).getByText('approved')).toBeInTheDocument();
    expect(within(ok).getByText('by expert:x')).toBeInTheDocument();
    expect(screen.getByTestId('heldout-note')).toHaveTextContent('hidden from designers');
    expect(screen.getByTestId('actor-note')).toHaveTextContent('expert:tester');
  });

  it('approve goes through an alert dialog that shows the actor; the backend call carries the sha', async () => {
    const f = mockApi(() => json(variantView({ sha256: 'sha256:bbb' })));
    const onChanged = vi.fn();
    withSession(<VariantPanelView view={variantView()} onChanged={onChanged} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole('checkbox', { name: 'Select v-dev' }));
    await user.click(screen.getByRole('button', { name: 'Approve selected (1)' }));
    const dlg = await screen.findByRole('alertdialog');
    expect(dlg).toHaveTextContent('as expert:tester');
    expect(dlg).toHaveTextContent('v-dev');
    expect(dlg).toHaveTextContent('append-only');
    // nothing is sent until the person confirms
    expect(f.mock.calls.some(c => String(c[0]).includes('/approve'))).toBe(false);
    await user.click(within(dlg).getByRole('button', { name: 'Approve as expert:tester' }));
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    const call = f.mock.calls.find(c => String(c[0]).endsWith('/variants/approve'))!;
    expect(JSON.parse(String((call[1] as RequestInit).body))).toEqual({
      path: 'suites/bench/variants/a.variants.yaml',
      expected_sha256: 'sha256:aaa',
      ids: ['v-dev'],
    });
  });

  it('never approves by default: no selection means the buttons are disabled', () => {
    withSession(<VariantPanelView view={variantView()} onChanged={() => {}} />);
    expect(screen.getByRole('button', { name: /Approve selected \(0\)/ })).toBeDisabled();
    expect(screen.getByRole('button', { name: /Reject selected \(0\)/ })).toBeDisabled();
  });

  it('read-only server: explains and disables every action', () => {
    withSession(
      <VariantPanelView view={variantView({ writes_allowed: false })} onChanged={() => {}} />,
      {
        writes_allowed: false,
      }
    );
    expect(screen.getByTestId('readonly-note')).toHaveTextContent('--allow-writes');
    expect(screen.getByRole('button', { name: 'Edit v-dev' })).toBeDisabled();
  });

  it('no actor configured: decisions are disabled with instructions', () => {
    withSession(<VariantPanelView view={variantView({ actor: null })} onChanged={() => {}} />, {
      actor: null,
      actor_help: 'Run `kestrel config set actor expert:<handle>` and restart the server.',
    });
    expect(screen.getByRole('alert')).toHaveTextContent('kestrel config set actor');
    expect(screen.getByRole('button', { name: 'Edit v-dev' })).toBeDisabled();
  });

  it('backend validation errors (422) are listed in full inside the dialog; nothing is closed over them', async () => {
    mockApi(() =>
      json(
        { error: 'validation_failed', errors: ['split: bad value', 'direction: not allowed'] },
        422
      )
    );
    withSession(<VariantPanelView view={variantView()} onChanged={() => {}} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'Edit v-dev' }));
    expect(screen.getByText(/Allowed for ablated: degrade, improve, none/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Save edit' }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('split: bad value');
    expect(alert).toHaveTextContent('direction: not allowed');
  });

  it('only offers the directions the backend allows for the kind', async () => {
    const view = variantView();
    view.variant_set.variants[0] = { ...view.variant_set.variants[0]!, kind: 'mutated' };
    withSession(<VariantPanelView view={view} onChanged={() => {}} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'Edit v-dev' }));
    expect(screen.getByText(/Allowed for mutated: degrade\./)).toBeInTheDocument();
  });

  it('409: the stale dialog explains, shows what changed, and reload refetches', async () => {
    mockApi(url => {
      if (url.includes('/history/object')) {
        const sha = new URL(url, 'http://x').searchParams.get('sha256');
        return json({
          path: 'p',
          sha256: sha,
          text: sha === 'sha256:aaa' ? 'a: 1\nb: 2\n' : 'a: 1\nb: 3\n',
        });
      }
      return json(
        {
          error: 'conflict',
          detail: 'the file changed since you loaded it',
          path: 'p',
          expected_sha256: 'sha256:aaa',
          current_sha256: 'sha256:ccc',
        },
        409
      );
    });
    const onChanged = vi.fn();
    withSession(<VariantPanelView view={variantView()} onChanged={onChanged} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole('checkbox', { name: 'Select v-dev' }));
    await user.click(screen.getByRole('button', { name: 'Reject selected (1)' }));
    await user.click(await screen.findByRole('button', { name: 'Reject as expert:tester' }));
    const dlg = await screen.findByRole('alertdialog', {
      name: /changed while you were looking/,
    });
    expect(dlg).toHaveTextContent('Nothing was written');
    await waitFor(() => expect(within(dlg).getByTestId('diff-view')).toBeInTheDocument());
    expect(within(dlg).getByText('b: 3')).toBeInTheDocument();
    await user.click(within(dlg).getByRole('button', { name: 'Reload current version' }));
    expect(onChanged).toHaveBeenCalled();
  });

  it('unlogged outside changes: banner, per-row flag, approvals blocked until reviewed', () => {
    mockApi(() => json({ path: 'p', label: 'approved', snapshot: null, text: null }));
    withSession(
      <VariantPanelView view={variantView({ pending_unlogged: ['v-ok'] })} onChanged={() => {}} />
    );
    expect(screen.getByText('Changes made outside this panel')).toBeInTheDocument();
    expect(screen.getByText('changed outside the panel')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Log as reviewed by me' })).toBeEnabled();
    expect(screen.getByRole('button', { name: /Approve selected/ })).toBeDisabled();
  });

  it('the approval log is a timeline, newest first', () => {
    const view = variantView();
    view.log.push({
      timestamp: '2026-01-03T00:00:00+00:00',
      actor: 'expert:y',
      action: 'reject_variant',
      target: 'v-dev',
      details: { status: 'rejected' },
    });
    withSession(<VariantPanelView view={view} onChanged={() => {}} />);
    const log = screen.getByRole('region', { name: 'Approval log' });
    const items = within(log).getAllByRole('heading', { level: 3 });
    expect(items[0]).toHaveTextContent('v-dev rejected');
    expect(items[1]).toHaveTextContent('v-ok approved');
  });
});

describe('DiffView', () => {
  it('marks added/removed lines with symbols and screen-reader text, and counts them', () => {
    render(<DiffView oldText={'a\nb\nc\n'} newText={'a\nX\nc\n'} oldLabel="old" newLabel="new" />);
    expect(screen.getByLabelText('1 lines added, 1 removed')).toBeInTheDocument();
    const region = screen.getByRole('region', { name: 'Diff: old to new' });
    expect(within(region).getByText('removed:', { exact: false })).toBeInTheDocument();
    expect(region.querySelector('tr[data-op="add"]')).toHaveTextContent('+');
    expect(region.querySelector('tr[data-op="del"]')).toHaveTextContent('−');
  });
  it('says so when there is no difference', () => {
    render(<DiffView oldText="a" newText="a" oldLabel="old" newLabel="new" />);
    expect(screen.getByText(/No differences/)).toBeInTheDocument();
  });
});

describe('workspace home', () => {
  const ws = {
    name: 'w',
    schema_version: 'kestrel.workspace/v1',
    created: '2026-01-01T00:00:00Z',
    runs: 2,
    suites: [
      {
        dir: 'bench',
        error: null,
        suite_id: 'kestrel-design-bench-fixtures',
        version: '0.1.0',
        provenance: 'synthetic_fixture' as const,
        description: 'six cases',
        cases: [
          {
            case_id: 'dev-a',
            split: 'dev' as const,
            area: 'x',
            domain: 'y',
            path: 'suites/bench/cases/dev-a.yaml',
          },
          {
            case_id: 'held-b',
            split: 'heldout' as const,
            area: 'x',
            domain: 'y',
            path: 'suites/bench/cases/held-b.yaml',
          },
        ],
        variant_sets: ['suites/bench/variants/a.variants.yaml'],
        agent_spec: 'suites/bench/agents/a.yaml',
      },
      {
        dir: 'broken',
        error: 'ValueError: nope',
        suite_id: null,
        version: null,
        provenance: null,
        description: '',
        cases: [],
        variant_sets: [],
        agent_spec: null,
      },
    ],
    recent_changes: [
      {
        ts: '2026-01-02T00:00:00Z',
        path: 'suites/bench/a.yaml',
        sha256: 'sha256:1',
        by: 'external',
        label: null,
      },
      {
        ts: '2026-01-01T00:00:00Z',
        path: 'suites/bench/a.yaml',
        sha256: 'sha256:0',
        by: 'api',
        label: null,
      },
      {
        ts: '2026-01-01T00:00:00Z',
        path: 'x.variants.yaml.log.jsonl',
        sha256: 'sha256:2',
        by: 'api',
        label: null,
      },
    ],
  };
  it('lists suites, cases with splits, variant sets, recent changes; keeps the fixture banner', () => {
    withSession(<WorkspaceView ws={ws} onChanged={() => {}} />);
    expect(screen.getByTestId('provenance-banner')).toHaveTextContent('Synthetic fixture');
    expect(screen.getByRole('link', { name: 'dev-a' })).toHaveAttribute(
      'href',
      expect.stringContaining('#/ws/doc/')
    );
    expect(screen.getByRole('link', { name: 'a.variants.yaml' })).toHaveAttribute(
      'href',
      expect.stringContaining('#/ws/variants/')
    );
    expect(screen.getAllByText('Held-out').length).toBeGreaterThan(0);
    expect(screen.getByText(/This suite does not load: ValueError: nope/)).toBeInTheDocument();
    const recent = screen.getByRole('table', { name: 'Recent changes' });
    expect(within(recent).getAllByRole('row')).toHaveLength(2); // header + one per file, no log files
  });
  it('latestPerPath keeps the newest entry per file and drops logs', () => {
    expect(latestPerPath(ws.recent_changes).map(e => e.sha256)).toEqual(['sha256:1']);
  });
  it('proposing from the AgentSpec needs write mode', () => {
    withSession(<WorkspaceView ws={ws} onChanged={() => {}} />, { writes_allowed: false });
    expect(screen.getByRole('button', { name: 'Propose variants from AgentSpec' })).toBeDisabled();
  });
});

describe('document review', () => {
  const doc = (over: Record<string, unknown> = {}) => ({
    path: 'suites/bench/agents/a.yaml',
    sha256: 'sha256:' + 'a'.repeat(64),
    kind: 'agent_spec' as const,
    text: 'name: toy\n',
    parsed: null as unknown,
    validation: { ok: true, errors: [] as string[] },
    previous: null,
    ...over,
  });
  const spec = {
    name: 'toy',
    version: '1',
    summary: 'A toy agent',
    framework: 'custom',
    io_contract: '',
    claimed_capabilities: ['c1'],
    adapter: { kind: 'toy', ref: '', kwargs: {} },
    components: [
      {
        id: 'skill:a',
        kind: 'skill',
        description: 'does a',
        path: null,
        supports: ['c1'],
        enabled: true,
        removable: true,
      },
      {
        id: 'skill:b',
        kind: 'skill',
        description: 'does b',
        path: null,
        supports: [],
        enabled: false,
        removable: false,
      },
    ],
  };

  it('renders an AgentSpec (components, enabled state, adapter hidden from designers)', () => {
    render(<AgentSpecView spec={AgentSpec.parse(spec)} />);
    expect(screen.getByText('AgentSpec: toy 1')).toBeInTheDocument();
    expect(screen.getByText('skill:b').closest('tr')).toHaveTextContent('disabled');
    expect(screen.getByText(/hidden from designers/)).toBeInTheDocument();
  });

  it('an AgentSpec that drifted from the schema surfaces as an error panel, not a blank', () => {
    mockApi(() => json({ path: 'p', label: 'seen', snapshot: null, text: null }));
    render(<DocView_ doc={doc({ parsed: { name: 'toy' } })} />);
    expect(screen.getByRole('alert', { name: /Schema mismatch in AgentSpec/ })).toBeInTheDocument();
  });

  it('backend validation errors are listed and the rendered view is withheld', () => {
    mockApi(() => json({ path: 'p', label: 'seen', snapshot: null, text: null }));
    render(
      <DocView_
        doc={doc({
          validation: { ok: false, errors: ['components.0.kind: bad', 'name: missing'] },
        })}
      />
    );
    expect(screen.getByText('Backend validation: 2 issue(s)')).toBeInTheDocument();
    expect(screen.getByText('components.0.kind: bad')).toBeInTheDocument();
    expect(screen.queryByText(/AgentSpec: /)).not.toBeInTheDocument();
  });

  it('renders a design request with its split and acceptance criteria', () => {
    render(
      <RequestView
        r={RequestHeadline.parse({
          case_id: 'heldout-x',
          split: 'heldout',
          domain: 'bio',
          area: 'reasoning',
          intent: 'Evaluate literature reasoning',
          provenance: { kind: 'synthetic_fixture', author: 'maintainers', created: '2026-01-01' },
          required_capabilities: [
            { id: 'cap', description: 'd', construct_kind: 'reasoning', tags: [] },
          ],
          constraints: ['no network'],
          acceptance_criteria: [
            { id: 'ac1', description: 'needs expert', source: 'x', check: null },
          ],
          agent_spec: null,
        })}
      />
    );
    expect(screen.getByText('Design request: heldout-x')).toBeInTheDocument();
    expect(screen.getByText('Held-out')).toBeInTheDocument();
    expect(screen.getByText(/needs an expert/)).toBeInTheDocument();
  });
});

describe('run launcher', () => {
  const pre: Preflight = {
    suite: 'bench',
    provenance: 'synthetic_fixture',
    n_cases: 6,
    variants_file: 'variants/a.yaml',
    paid_note: 'Offline runs only. Paid or networked designers are never started from the UI.',
    designers: [
      {
        name: 'deterministic-template',
        known: true,
        offline: true,
        launchable: true,
        available: true,
        reason: '',
        requires_network: false,
        requires_paid_api: false,
        unsupported_cases: [],
      },
      {
        name: 'autoscibench',
        known: true,
        offline: true,
        launchable: true,
        available: false,
        reason: 'No public implementation found.',
        requires_network: false,
        requires_paid_api: false,
        unsupported_cases: [],
      },
      {
        name: 'generic-llm',
        known: true,
        offline: false,
        launchable: false,
        available: false,
        reason: 'Live LLM calls require --allow-paid-api.',
        requires_network: true,
        requires_paid_api: true,
        unsupported_cases: [],
      },
    ],
    preregistrations: [
      {
        path: 'preregistrations/p.yaml',
        study_id: 'S1',
        status: 'locked',
        matches_suite: false,
        problems: ['suite fingerprint: registered a, now b'],
      },
    ],
  };

  it('shows unsupported designers with reasons, offline vs paid, and prereg mismatches', () => {
    withSession(<LaunchView pre={pre} />);
    expect(screen.getByTestId('provenance-banner')).toBeInTheDocument();
    expect(screen.getByTestId('paid-note')).toHaveTextContent('Offline runs only');
    const auto = screen.getByText('autoscibench').closest('tr')!;
    expect(within(auto).getByText('unsupported here')).toBeInTheDocument();
    expect(within(auto).getByText('No public implementation found.')).toBeInTheDocument();
    const paid = screen.getByText('generic-llm').closest('tr')!;
    expect(within(paid).getByText('paid API')).toBeInTheDocument();
    expect(within(paid).getByRole('checkbox')).toBeDisabled();
    expect(screen.getByText('locked, MISMATCH')).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: /S1/ })).toBeDisabled();
    expect(screen.getByRole('radio', { name: /No pre-registration/ })).toBeChecked();
  });

  it('launching posts only offline designers and never a paid flag', async () => {
    const f = mockApi(() => json({ error: 'validation_failed', errors: ['nope'] }, 422));
    withSession(<LaunchView pre={pre} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: /Start offline run \(2 designers\)/ }));
    const call = await waitFor(() => {
      const c = f.mock.calls.find(x => String(x[0]) === '/api/workspace/jobs');
      if (!c) throw new Error('not called yet');
      return c;
    });
    const body = JSON.parse(String((call[1] as RequestInit).body)) as Record<string, unknown>;
    expect(body.designers).toEqual(['deterministic-template', 'autoscibench']);
    expect(JSON.stringify(body)).not.toMatch(/paid/);
    expect(await screen.findByRole('alert')).toHaveTextContent('nope');
  });
});

describe('job view', () => {
  const job = (over: Partial<Job> = {}): Job => ({
    schema_version: 'kestrel.job_status/v1',
    run_id: 'ui-1',
    state: 'running',
    suite: 'bench',
    designers: ['deterministic-template'],
    split: 'all',
    prereg: null,
    pid: 4242,
    created: 't',
    started: 't',
    finished: null,
    exit_code: null,
    log: 'job.log',
    command: [],
    error: null,
    ...over,
  });
  it('running: shows pid and log tail and offers cancel', async () => {
    const f = mockApi(() => json(job({ state: 'cancelled', error: 'cancelled by user' })));
    const onChanged = vi.fn();
    withSession(
      <JobView
        job={job()}
        log={{ run_id: 'ui-1', text: 'designing…', size: 9, truncated: false }}
        onChanged={onChanged}
      />
    );
    expect(screen.getByText('4242')).toBeInTheDocument();
    expect(screen.getByLabelText('Job log')).toHaveTextContent('designing…');
    await userEvent.setup().click(screen.getByRole('button', { name: 'Cancel job' }));
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(f.mock.calls.some(c => String(c[0]).endsWith('/jobs/ui-1/cancel'))).toBe(true);
  });
  it('done: links to the new run and offers no cancel', () => {
    withSession(
      <JobView job={job({ state: 'done', exit_code: 0 })} log={null} onChanged={() => {}} />
    );
    expect(screen.getByRole('link', { name: 'Open the new run' })).toHaveAttribute(
      'href',
      '#/runs/ui-1'
    );
    expect(screen.queryByRole('button', { name: 'Cancel job' })).not.toBeInTheDocument();
    expect(screen.getByText('(no output yet)')).toBeInTheDocument();
  });
});

describe('event store', () => {
  it('counts file changes per path and tracks job states', () => {
    const s = new EventStore();
    s.push({ type: 'file_changed', path: 'a', sha256: 'x', by: 'external' });
    s.push({ type: 'file_changed', path: 'a', sha256: 'y', by: 'api' });
    s.push({ type: 'job_status', run_id: 'r', state: 'running' });
    s.push({ type: 'heartbeat', ts: 't' });
    const snap = s.getSnapshot();
    expect(snap.files.a).toEqual({ n: 2, by: 'api', sha256: 'y' });
    expect(snap.jobs.r).toBe('running');
    expect(snap.connected).toBe(true);
    s.problem('stream interrupted');
    expect(s.getSnapshot().problem).toBe('stream interrupted');
  });
});

describe('LoadErrorPanel for the workspace API', () => {
  it('explains a missing server', () => {
    render(<LoadErrorPanel error={new DriftError('x', ['bad'], { detectedBy: 'api' })} />);
    expect(screen.getByRole('alert')).toBeInTheDocument();
  });
});
