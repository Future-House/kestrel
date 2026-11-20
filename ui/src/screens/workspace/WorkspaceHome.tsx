/** Workspace home: suites, cases, variant sets, agent specs, and recent changes. */
import { useState } from 'react';
import { Badge } from '@feathers/components/badge';
import { Button } from '@feathers/components/button';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@feathers/components/table';
import { useFileVersion } from '@/app/eventStore';
import { href, navigate } from '@/app/routing';
import { useSession } from '@/app/sessionContext';
import { useResource } from '@/app/useResource';
import { ActionError } from '@/components/ActionError';
import { ProvenanceBadge, SplitBadge } from '@/components/Badges';
import { EmptyState, LoadingBlock, Mono, Section } from '@/components/Layout';
import { LoadErrorPanel } from '@/components/LoadErrorPanel';
import { ProvenanceBanner } from '@/components/ProvenanceBanner';
import {
  fetchWorkspace,
  proposeVariants,
  type Provenance,
  type WorkspaceOverview,
  type WsSuite,
} from '@/data';
import { latestPerPath } from './recent';
import { useWrite } from './useWrite';

export function WorkspaceHome() {
  const version = useFileVersion();
  const [res, reload] = useResource(`workspace|${version}`, s => fetchWorkspace(s));
  if (res.status === 'loading') return <LoadingBlock label="workspace" />;
  if (res.status === 'error') return <LoadErrorPanel error={res.error} onRetry={reload} />;
  return <WorkspaceView ws={res.data} onChanged={reload} />;
}

export function WorkspaceView({ ws, onChanged }: { ws: WorkspaceOverview; onChanged: () => void }) {
  const provenances = [
    ...new Set(ws.suites.map(s => s.provenance).filter((p): p is Provenance => p !== null)),
  ];
  const recent = latestPerPath(ws.recent_changes);
  return (
    <div className="space-y-4">
      <header>
        <h1 className="text-xl font-bold">Workspace: {ws.name}</h1>
        <p className="text-sm text-muted-foreground">
          {ws.suites.length} suite{ws.suites.length === 1 ? '' : 's'} /{' '}
          <a className="underline" href={href({ name: 'runs' })}>
            {ws.runs} run{ws.runs === 1 ? '' : 's'}
          </a>{' '}
          / created {ws.created.slice(0, 10)}
        </p>
      </header>
      {provenances.map(p => (
        <ProvenanceBanner key={p} provenance={p} />
      ))}
      {ws.suites.length === 0 ? (
        <EmptyState>
          No suites yet. Copy one in with{' '}
          <code>kestrel workspace new-suite --from src/kestrel/examples/design_bench</code>.
        </EmptyState>
      ) : null}
      {ws.suites.map(s => (
        <SuiteCard key={s.dir} suite={s} onChanged={onChanged} />
      ))}
      <Section
        title="Recent changes"
        id="recent"
        description="Latest saved version of each file, whoever changed it (you, an agent, an editor, the CLI)."
      >
        {recent.length === 0 ? (
          <EmptyState>
            Nothing recorded yet. Open a file or edit one; versions are kept here.
          </EmptyState>
        ) : (
          <Table aria-label="Recent changes">
            <TableHeader>
              <TableRow>
                <TableHead>File</TableHead>
                <TableHead>When (UTC)</TableHead>
                <TableHead>By</TableHead>
                <TableHead>
                  <span className="sr-only">Diff</span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {recent.map(e => (
                <TableRow key={e.path}>
                  <TableCell>
                    <Mono>{e.path}</Mono>
                  </TableCell>
                  <TableCell>
                    <time dateTime={e.ts}>{e.ts.slice(0, 19).replace('T', ' ')}</time>
                  </TableCell>
                  <TableCell>{e.label ? `${e.by} (${e.label})` : e.by}</TableCell>
                  <TableCell>
                    <a className="underline" href={href({ name: 'ws_diff', path: e.path })}>
                      What changed
                    </a>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </Section>
    </div>
  );
}

function SuiteCard({ suite, onChanged }: { suite: WsSuite; onChanged: () => void }) {
  const session = useSession();
  const [write, run, clear] = useWrite();
  const [proposed, setProposed] = useState<string | null>(null);
  const canWrite = !!session?.writes_allowed;
  const title = `Suite ${suite.suite_id ?? suite.dir}${suite.version ? ` v${suite.version}` : ''}`;
  return (
    <Section
      title={title}
      id={`suite-${suite.dir}`}
      description={suite.description || undefined}
      actions={
        <div className="flex flex-wrap items-center gap-2">
          <ProvenanceBadge provenance={suite.provenance} />
          {suite.agent_spec ? (
            <Button
              size="sm"
              variant="outline"
              disabled={!canWrite || write.pending}
              onClick={async () => {
                clear();
                const out = await run(() => proposeVariants(suite.dir));
                if (out) {
                  setProposed(out.path);
                  onChanged();
                }
              }}
            >
              Propose variants from AgentSpec
            </Button>
          ) : null}
          <Button
            size="sm"
            variant="outline"
            onClick={() => navigate({ name: 'ws_launch', suite: suite.dir })}
          >
            Run…
          </Button>
        </div>
      }
    >
      {suite.error ? (
        <p role="alert" className="font-mono text-xs">
          This suite does not load: {suite.error}
        </p>
      ) : (
        <div className="space-y-3">
          <p className="text-sm">
            Directory <Mono>suites/{suite.dir}</Mono>
            {suite.agent_spec ? (
              <>
                {' '}
                / AgentSpec{' '}
                <a className="underline" href={href({ name: 'ws_doc', path: suite.agent_spec })}>
                  <Mono>{suite.agent_spec.split('/').pop() ?? suite.agent_spec}</Mono>
                </a>
              </>
            ) : (
              <> / no AgentSpec declared</>
            )}
          </p>
          <div>
            <h3 className="mb-1 text-sm font-medium">Variant sets</h3>
            {suite.variant_sets.length === 0 ? (
              <p className="text-sm text-muted-foreground">
                None yet.{' '}
                {suite.agent_spec
                  ? 'Use “Propose variants from AgentSpec” (deterministic, no model).'
                  : 'Declare an AgentSpec in suite.yaml first.'}
              </p>
            ) : (
              <ul className="list-disc pl-5 text-sm">
                {suite.variant_sets.map(v => (
                  <li key={v}>
                    <a className="underline" href={href({ name: 'ws_variants', path: v })}>
                      <Mono>{v.split('/').pop() ?? v}</Mono>
                    </a>
                  </li>
                ))}
              </ul>
            )}
            {proposed ? (
              <p role="status" className="mt-1 text-sm">
                Proposed.{' '}
                <a className="underline" href={href({ name: 'ws_variants', path: proposed })}>
                  Review it
                </a>
                . Nothing is approved.
              </p>
            ) : null}
            {write.error ? (
              <div className="mt-2">
                <ActionError error={write.error} />
              </div>
            ) : null}
          </div>
          <Table aria-label={`Cases in ${suite.dir}`}>
            <TableHeader>
              <TableRow>
                <TableHead>Case</TableHead>
                <TableHead>Split</TableHead>
                <TableHead>Area</TableHead>
                <TableHead>Domain</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {suite.cases.map(c => (
                <TableRow key={c.case_id}>
                  <TableCell>
                    <a className="underline" href={href({ name: 'ws_doc', path: c.path })}>
                      <Mono>{c.case_id}</Mono>
                    </a>
                  </TableCell>
                  <TableCell>
                    <SplitBadge split={c.split} what="case" />
                  </TableCell>
                  <TableCell>{c.area}</TableCell>
                  <TableCell>{c.domain}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
          {suite.cases.length === 0 ? <Badge variant="outline">no cases</Badge> : null}
        </div>
      )}
    </Section>
  );
}
