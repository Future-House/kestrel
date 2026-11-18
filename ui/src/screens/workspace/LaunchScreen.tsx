/** Run launcher: pre-flight first (what is unsupported and why, offline vs paid, prereg status). */
import { useState } from 'react';
import { Button } from '@feathers/components/button';
import {
  Table,
  TableBody,
  TableCaption,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@feathers/components/table';
import { href, navigate } from '@/app/routing';
import { useSession } from '@/app/sessionContext';
import { useResource } from '@/app/useResource';
import { ActionError } from '@/components/ActionError';
import { LoadingBlock, Mono, Section } from '@/components/Layout';
import { LoadErrorPanel } from '@/components/LoadErrorPanel';
import { ProvenanceBanner } from '@/components/ProvenanceBanner';
import { StatusChip } from '@/components/StatusChip';
import { fetchPreflight, launchJob, type Preflight } from '@/data';
import { useWrite } from './useWrite';

export function LaunchScreen({ suite }: { suite: string }) {
  const [res, reload] = useResource(`preflight|${suite}`, s => fetchPreflight(suite, s));
  if (res.status === 'loading') return <LoadingBlock label="pre-flight" />;
  if (res.status === 'error') return <LoadErrorPanel error={res.error} onRetry={reload} />;
  return <LaunchView pre={res.data} />;
}

export function LaunchView({ pre }: { pre: Preflight }) {
  const session = useSession();
  const canWrite = !!session?.writes_allowed;
  const launchable = pre.designers.filter(d => d.launchable);
  const [chosen, setChosen] = useState<ReadonlySet<string>>(new Set(launchable.map(d => d.name)));
  const [split, setSplit] = useState<'all' | 'dev' | 'heldout'>('all');
  const [prereg, setPrereg] = useState<string>('');
  const [write, run] = useWrite();

  const toggle = (n: string) =>
    setChosen(prev => {
      const s = new Set(prev);
      if (s.has(n)) s.delete(n);
      else s.add(n);
      return s;
    });

  async function go() {
    const job = await run(() =>
      launchJob({
        suite: pre.suite,
        designers: [...chosen],
        split,
        prereg: prereg || undefined,
      })
    );
    if (job) navigate({ name: 'ws_job', runId: job.run_id });
  }

  return (
    <div className="space-y-4">
      <header>
        <h1 className="text-xl font-bold">Run suite {pre.suite}</h1>
        <p className="text-sm text-muted-foreground">
          {pre.n_cases} cases · variants file <Mono>{pre.variants_file ?? 'none'}</Mono>
        </p>
      </header>
      <ProvenanceBanner provenance={pre.provenance} />
      <p className="rounded-md border border-dashed px-3 py-2 text-sm" data-testid="paid-note">
        {pre.paid_note}
      </p>
      <Section
        title="Pre-flight: designers"
        id="designers"
        description="Unsupported designers are not hidden: bench records each as unsupported with its reason."
      >
        <Table aria-label="Designers">
          <TableCaption>
            “Offline” = no network and no paid API. Only offline designers can be launched here.
          </TableCaption>
          <TableHeader>
            <TableRow>
              <TableHead className="w-8">
                <span className="sr-only">Include</span>
              </TableHead>
              <TableHead>Designer</TableHead>
              <TableHead>Cost</TableHead>
              <TableHead>Availability</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {pre.designers.map(d => (
              <TableRow key={d.name}>
                <TableCell>
                  <input
                    type="checkbox"
                    className="size-4"
                    aria-label={`Include ${d.name}`}
                    disabled={!d.launchable}
                    checked={chosen.has(d.name)}
                    onChange={() => toggle(d.name)}
                  />
                </TableCell>
                <TableCell>
                  <Mono>{d.name}</Mono>
                </TableCell>
                <TableCell>
                  {d.offline ? (
                    <StatusChip tone="good" label="offline" />
                  ) : (
                    <StatusChip
                      tone="warn"
                      label={d.requires_paid_api ? 'paid API' : 'network'}
                      srDetail="cannot be launched from the UI"
                    />
                  )}
                </TableCell>
                <TableCell className="whitespace-normal">
                  {d.available ? (
                    <StatusChip tone="good" label="available" />
                  ) : (
                    <StatusChip tone="neutral" label="unsupported here" />
                  )}
                  {d.reason ? (
                    <p className="mt-1 text-xs text-muted-foreground">{d.reason}</p>
                  ) : null}
                  {d.unsupported_cases.length ? (
                    <p className="mt-1 text-xs text-muted-foreground">
                      Unsupported on {d.unsupported_cases.length} case(s):{' '}
                      {d.unsupported_cases.map(c => c.case_id).join(', ')}
                    </p>
                  ) : null}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </Section>
      <Section
        title="Pre-registration"
        id="prereg"
        description="A locked pre-registration makes the run refuse to deviate from it. Locking is done in the CLI (kestrel prereg lock)."
      >
        {pre.preregistrations.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            None in this workspace: this run is exploratory (not pre-registered).
          </p>
        ) : (
          <ul className="space-y-1 text-sm">
            {pre.preregistrations.map(p => (
              <li key={p.path} className="flex flex-wrap items-center gap-2">
                <label className="flex items-center gap-2">
                  <input
                    type="radio"
                    name="prereg"
                    disabled={p.status !== 'locked' || p.matches_suite === false}
                    checked={prereg === p.path}
                    onChange={() => setPrereg(p.path)}
                  />
                  <Mono>{p.study_id ?? p.path}</Mono>
                </label>
                <StatusChip
                  tone={p.status === 'locked' ? (p.matches_suite ? 'good' : 'bad') : 'warn'}
                  label={
                    p.status === 'locked'
                      ? p.matches_suite
                        ? 'locked, matches this suite'
                        : 'locked, MISMATCH'
                      : p.status
                  }
                />
                {p.problems.map(x => (
                  <span key={x} className="font-mono text-xs">
                    {x}
                  </span>
                ))}
              </li>
            ))}
            <li>
              <label className="flex items-center gap-2">
                <input
                  type="radio"
                  name="prereg"
                  checked={prereg === ''}
                  onChange={() => setPrereg('')}
                />
                No pre-registration (exploratory run)
              </label>
            </li>
          </ul>
        )}
      </Section>
      <Section title="Launch" id="launch">
        <div className="flex flex-wrap items-center gap-3">
          <label className="flex items-center gap-2 text-sm">
            Split
            <select
              className="rounded-md border bg-card px-2 py-1"
              value={split}
              onChange={e => setSplit(e.target.value as typeof split)}
            >
              <option value="all">all</option>
              <option value="dev">dev only</option>
              <option value="heldout">held-out only</option>
            </select>
          </label>
          <Button
            disabled={!canWrite || chosen.size === 0 || write.pending}
            onClick={() => void go()}
          >
            {write.pending
              ? 'Starting…'
              : `Start offline run (${chosen.size} designer${chosen.size === 1 ? '' : 's'})`}
          </Button>
          {!canWrite ? (
            <span className="text-sm text-muted-foreground">
              Read-only server: start with <code>--allow-writes</code>.
            </span>
          ) : null}
          <a className="text-sm underline" href={href({ name: 'ws' })}>
            Back to workspace
          </a>
        </div>
        {write.error ? (
          <div className="mt-3">
            <ActionError error={write.error} />
          </div>
        ) : null}
      </Section>
    </div>
  );
}
