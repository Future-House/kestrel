import type { ReactNode } from 'react';
import {
  Table,
  TableBody,
  TableCaption,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@feathers/components/table';
import { Typography } from '@feathers/components/typography';
import { href } from '@/app/routing';
import { useResource } from '@/app/useResource';
import {
  EmptyState,
  KeyValues,
  LoadingBlock,
  Mono,
  NotRecorded,
  Section,
} from '@/components/Layout';
import { LoadErrorPanel } from '@/components/LoadErrorPanel';
import { fetchBenchUsage, fetchHarvestUsage, fetchUsage } from '@/data/api';
import type { BenchUsage, HarvestUsage, Snapshot, UsageCoverage } from '@/data/usage';

const link = 'underline underline-offset-2';
const counters = ['Input tokens', 'Output tokens', 'LLM cost (USD)'];
const numberFormat = new Intl.NumberFormat('en-US', { maximumSignificantDigits: 12 });

function value(x: string | number | null | undefined) {
  if (x == null || x === '') return <NotRecorded />;
  return typeof x === 'number' ? numberFormat.format(x) : x;
}

function coverage(c: UsageCoverage) {
  return (
    <>
      {value(c.known_usd)}{' '}
      <span className="text-muted-foreground">
        ({c.with_cost}/{c.executions} IDs with cost
        {c.conflicting_costs ? `; ${c.conflicting_costs} conflicting` : ''})
      </span>
    </>
  );
}

function UsageTable({
  columns,
  caption,
  children,
}: {
  columns: string[];
  caption: string;
  children: ReactNode;
}) {
  return (
    <Table>
      <TableCaption>{caption}</TableCaption>
      <TableHeader>
        <TableRow>
          {columns.map(c => (
            <TableHead key={c} scope="col">
              {c}
            </TableHead>
          ))}
        </TableRow>
      </TableHeader>
      <TableBody>{children}</TableBody>
    </Table>
  );
}

export function UsageList() {
  const [res, reload] = useResource('usage', fetchUsage);
  return (
    <>
      <Typography variant="h1">Usage</Typography>
      <p className="text-sm text-muted-foreground">
        This view covers local Kosmos harvests and benchmark agent results. Provider-reported LLM
        cost is not billed cost.
      </p>
      {res.status === 'loading' && <LoadingBlock label="usage" />}
      {res.status === 'error' && <LoadErrorPanel error={res.error} onRetry={reload} />}
      {res.status === 'ok' && (
        <>
          {res.data.projects.length > 0 && (
            <Section title="Harvests by recorded project">
              <UsageTable
                columns={[
                  'Project ID',
                  'Harvests',
                  'Known LLM cost (USD)',
                  'Cross-project IDs excluded',
                ]}
                caption="Known subtotals from local observations, counted once per execution ID. Coverage is limited to identified executions; these are not project totals."
              >
                {res.data.projects.map(p => (
                  <TableRow key={p.project_id}>
                    <TableCell>
                      <Mono>{p.project_id}</Mono>
                    </TableCell>
                    <TableCell>{p.runs}</TableCell>
                    <TableCell>{coverage(p.coverage)}</TableCell>
                    <TableCell>{p.cross_project_excluded}</TableCell>
                  </TableRow>
                ))}
              </UsageTable>
            </Section>
          )}
          <Section title="Kosmos harvests">
            {res.data.harvests.length ? (
              <UsageTable
                columns={[
                  'Local harvest',
                  'Run ID',
                  'Project ID',
                  'Provider job',
                  'Session ID',
                  'Run / usage status',
                  'Known LLM cost (USD)',
                ]}
                caption="Linked execution subtotals may include the same executions in multiple harvests. Do not add these rows."
              >
                {res.data.harvests.map(h => (
                  <TableRow key={h.key}>
                    <TableCell>
                      <a
                        className={link}
                        href={href({ name: 'usage_run', kind: 'harvest', key: h.key })}
                      >
                        <Mono>{h.key === '.' ? 'Selected directory' : h.key}</Mono>
                      </a>
                    </TableCell>
                    <TableCell>{value(h.run_id)}</TableCell>
                    <TableCell>{value(h.project_id)}</TableCell>
                    <TableCell>{value(h.pipeline)}</TableCell>
                    <TableCell>{value(h.session_id)}</TableCell>
                    <TableCell>
                      {h.status} / {h.usage_status}
                    </TableCell>
                    <TableCell>{coverage(h.coverage)}</TableCell>
                  </TableRow>
                ))}
              </UsageTable>
            ) : (
              <EmptyState>
                {res.data.harvest_scope === 'disabled' ? (
                  <>
                    To inspect local Kosmos harvests, start the server with{' '}
                    <code>--kosmos-logs-dir</code>.
                  </>
                ) : res.data.harvest_scope === 'unavailable' ? (
                  'The configured harvest directory is unavailable.'
                ) : (
                  'No Kosmos harvests found in the configured directory.'
                )}
              </EmptyState>
            )}
          </Section>
          <Section title="Benchmark runs">
            {res.data.benches.length ? (
              <UsageTable
                columns={['Run ID', 'Suite ID', 'Created', 'Run file']}
                caption="Benchmarks under the server’s runs directory. A recorded run may have no agent results or provider usage."
              >
                {res.data.benches.map(b => (
                  <TableRow key={b.run_id}>
                    <TableCell>
                      <a
                        className={link}
                        href={href({ name: 'usage_run', kind: 'bench', key: b.run_id })}
                      >
                        <Mono>{b.run_id}</Mono>
                      </a>
                    </TableCell>
                    <TableCell>{value(b.suite_id)}</TableCell>
                    <TableCell>{value(b.created)}</TableCell>
                    <TableCell>{b.status}</TableCell>
                  </TableRow>
                ))}
              </UsageTable>
            ) : (
              <EmptyState>No benchmark runs found.</EmptyState>
            )}
          </Section>
        </>
      )}
    </>
  );
}

function HarvestDetails({ run }: { run: HarvestUsage }) {
  return (
    <>
      <Section title="Harvest summary">
        <KeyValues
          items={[
            ['Local harvest', <Mono>{run.key}</Mono>],
            ['Run ID', value(run.run_id)],
            ['Project ID', value(run.project_id)],
            ['Provider job', value(run.pipeline)],
            ['Session ID', value(run.session_id)],
            ['Run status', run.status],
            ['Usage status', run.usage_status],
            ['Usage HTTP status at collection', value(run.usage_http)],
            ['Known linked LLM cost (USD)', coverage(run.coverage)],
            ['Foreign execution IDs excluded', run.foreign_excluded],
          ]}
        />
      </Section>
      <Section
        title="Requested session and associated executions"
        description="The manifest supplies project and session identifiers and project task membership. The usage file supplies provider-reported LLM counters. Neither membership establishes a parent–child relationship."
      >
        {run.executions.length ? (
          <UsageTable
            columns={['Execution ID', 'Association', ...counters, 'Details']}
            caption="One row per execution ID. Recorded zero may reflect a posting delay; a missing or conflicting value is not zero."
          >
            {run.executions.map(e => (
              <TableRow key={e.execution_id}>
                <TableCell>
                  <Mono>{e.execution_id}</Mono>
                </TableCell>
                <TableCell>
                  {e.association}
                  {e.shared && <p>Seen in multiple harvests</p>}
                </TableCell>
                <TableCell>{value(e.input)}</TableCell>
                <TableCell>{value(e.output)}</TableCell>
                <TableCell>{value(e.usd)}</TableCell>
                <TableCell>
                  <details className="whitespace-normal">
                    <summary className="cursor-pointer">Breakdown</summary>
                    <p>
                      Usage source: <code>usage_session.json</code>.
                    </p>
                    {e.conflicts.length > 0 && (
                      <p>Conflicting observations: {e.conflicts.join(', ')}.</p>
                    )}
                    <KeyValues
                      items={[
                        ['Execution metadata', value(e.metadata_file)],
                        ['Created', value(e.created_at)],
                        ['Started', value(e.started_at)],
                        ['Ended', value(e.ended_at)],
                        [
                          'Recorded parent references',
                          e.parent_assertions.length ? (
                            <ul>
                              {e.parent_assertions.map(p => (
                                <li key={p.field}>
                                  {p.field}: <Mono>{p.id}</Mono>
                                </li>
                              ))}
                            </ul>
                          ) : (
                            <NotRecorded />
                          ),
                        ],
                      ]}
                    />
                    {e.by_model.length ? (
                      <UsageTable
                        columns={['Model', ...counters]}
                        caption="Provider model breakdown for this execution."
                      >
                        {e.by_model.map((m, i) => (
                          <TableRow key={i}>
                            <TableCell>{value(m.model)}</TableCell>
                            <TableCell>{value(m.input)}</TableCell>
                            <TableCell>{value(m.output)}</TableCell>
                            <TableCell>{value(m.usd)}</TableCell>
                          </TableRow>
                        ))}
                      </UsageTable>
                    ) : (
                      <p>
                        Per-model usage: <NotRecorded />
                      </p>
                    )}
                  </details>
                </TableCell>
              </TableRow>
            ))}
          </UsageTable>
        ) : (
          <EmptyState>No execution IDs recorded for this harvest.</EmptyState>
        )}
      </Section>
      <Section
        title="Persona tree remainder (not this session)"
        description="Provider subagent_* totals are the persona/project tree remainder. They are not this chat's cost, are never added to session subtotals, and can be shared by sibling sessions."
      >
        <KeyValues
          items={counters.map((name, i) => [
            name,
            value([run.remainder.input, run.remainder.output, run.remainder.usd][i]),
          ])}
        />
      </Section>
    </>
  );
}

function snapshotCost(cost: NonNullable<Snapshot>['cost']) {
  return cost?.amount != null ? (
    <>
      {value(cost.amount)} {value(cost.currency)} ({cost.kind.replaceAll('_', ' ')})
    </>
  ) : (
    <NotRecorded />
  );
}

function tokenCounts(t: NonNullable<Snapshot>['tokens']) {
  return (
    <>
      Input: {value(t.input)}; output: {value(t.output)}; total: {value(t.total)}; cached:{' '}
      {value(t.cached)}; reasoning: {value(t.reasoning)}.
    </>
  );
}

export function SnapshotDetails({ snapshot: s }: { snapshot: Snapshot }) {
  if (!s)
    return (
      <p>
        Usage: <NotRecorded />
      </p>
    );
  return (
    <>
      <KeyValues
        items={[
          ['Execution ID', value(s.execution_id)],
          ['Scope', s.scope],
          ['Provider', value(s.provider)],
          ['Model', value(s.model)],
          ['Source', s.source.replaceAll('_', ' ')],
          ['Completeness', s.completeness],
          ['Cost', snapshotCost(s.cost)],
          ['Tokens', tokenCounts(s.tokens)],
          [
            'Includes children',
            s.includes_children == null ? <NotRecorded /> : s.includes_children ? 'yes' : 'no',
          ],
          ['Child overlap', s.child_overlap],
          ['This-session child cost', snapshotCost(s.child_cost)],
          [
            'This-session child tokens',
            s.child_tokens ? tokenCounts(s.child_tokens) : <NotRecorded />,
          ],
          ['Collected', value(s.collected_at)],
          ['Started', value(s.started_at)],
          ['Ended', value(s.ended_at)],
          ['Elapsed (seconds)', value(s.elapsed_seconds)],
        ]}
      />
      {s.by_model.length ? (
        <UsageTable
          columns={['Model', 'Provider', 'Tokens', 'Cost']}
          caption="Model rows as recorded in the snapshot. Edison snapshots can flatten model rows across executions."
        >
          {s.by_model.map((m, i) => (
            <TableRow key={i}>
              <TableCell>{value(m.model)}</TableCell>
              <TableCell>{value(m.provider)}</TableCell>
              <TableCell>{tokenCounts(m.tokens)}</TableCell>
              <TableCell>{snapshotCost(m.cost)}</TableCell>
            </TableRow>
          ))}
        </UsageTable>
      ) : (
        <p>
          Per-model usage: <NotRecorded />
        </p>
      )}
    </>
  );
}

function BenchDetails({ run }: { run: BenchUsage }) {
  return (
    <>
      <p className="text-sm text-muted-foreground">
        Run and task snapshots come from benchmark agent result files. Timings may be Kestrel client
        wall clock. Snapshots can overlap and are not added together.
      </p>
      {run.groups.length ? (
        run.groups.map(g => (
          <Section key={`${g.case_id}/${g.designer}`} title={`${g.case_id} / ${g.designer}`}>
            {g.unavailable ? (
              <EmptyState>The agent-run manifest or a result it names is unavailable.</EmptyState>
            ) : (
              g.results.map(r => (
                <details
                  key={r.variant === null ? 'reference' : `variant:${r.variant}`}
                  className="my-2 rounded border p-2"
                >
                  <summary className="cursor-pointer">
                    {r.variant === null ? 'Reference' : `Variant ${r.variant}`} / {r.agent} /{' '}
                    {r.status} / {snapshotCost(r.usage?.cost ?? null)}
                  </summary>
                  <SnapshotDetails snapshot={r.usage} />
                  {r.tasks.map(t => (
                    <details key={t.task_id} className="my-2 border-l pl-3">
                      <summary className="cursor-pointer">
                        Task {t.task_id} / {t.status} / {snapshotCost(t.usage?.cost ?? null)}
                      </summary>
                      <SnapshotDetails snapshot={t.usage} />
                    </details>
                  ))}
                </details>
              ))
            )}
          </Section>
        ))
      ) : (
        <EmptyState>
          No benchmark agent-run manifests found. Agent results may not have been written.
        </EmptyState>
      )}
    </>
  );
}

export function UsageRun({ kind, runKey }: { kind: 'harvest' | 'bench'; runKey: string }) {
  const [res, reload] = useResource(`usage:${kind}:${runKey}`, async signal =>
    kind === 'harvest'
      ? { kind, run: await fetchHarvestUsage(runKey, signal) }
      : { kind, run: await fetchBenchUsage(runKey, signal) }
  );
  return (
    <>
      <a className={link} href={href({ name: 'usage' })}>
        Back to usage
      </a>
      <Typography variant="h1">
        {kind === 'harvest' ? 'Kosmos harvest usage' : `Benchmark usage: ${runKey}`}
      </Typography>
      <p className="text-sm text-muted-foreground">
        Provider-reported LLM cost is not billed cost.
      </p>
      {res.status === 'loading' && <LoadingBlock label="run usage" />}
      {res.status === 'error' && <LoadErrorPanel error={res.error} onRetry={reload} />}
      {res.status === 'ok' &&
        (res.data.kind === 'harvest' ? (
          <HarvestDetails run={res.data.run} />
        ) : (
          <BenchDetails run={res.data.run} />
        ))}
    </>
  );
}
