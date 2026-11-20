import { Badge } from '@feathers/components/badge';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@feathers/components/table';
import { SplitBadge, DesignStatusBadge } from '@/components/Badges';
import { JsonBlock, KeyValues, Mono, NotRecorded, Section } from '@/components/Layout';
import { StatusChip } from '@/components/StatusChip';
import {
  caseRows,
  designerAvailability,
  explicitAggregation,
  fmtDate,
  fmtValue,
  shortHash,
  type InputFile,
  type Run,
} from '@/data';
import { Caveats } from './Caveats';

export function InputsTable({ run }: { run: Run }) {
  const inputs = run.inputs;
  if (!inputs) {
    return (
      <Section title="Inputs" id="inputs">
        <NotRecorded what="Not recorded: this run predates input snapshots (migrated from an older run.json), so what the scientist asked for is not in the run directory." />
      </Section>
    );
  }
  const rows: [string, InputFile | null][] = [
    ['suite manifest', inputs.suite_manifest],
    ...Object.entries(inputs.cases).map(([id, f]): [string, InputFile | null] => [`case ${id}`, f]),
    ['agent spec', inputs.agent_spec],
    ['variant set', inputs.variant_set],
    ['variant approval log', inputs.variant_log],
    ['metric profile', inputs.metric_profile],
    ['pre-registration', inputs.preregistration],
  ];
  return (
    <Section
      title="Inputs"
      id="inputs"
      description="Byte-for-byte copies of the files this run used, inside the run directory."
    >
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Input</TableHead>
            <TableHead>Snapshot</TableHead>
            <TableHead>Original</TableHead>
            <TableHead>sha256</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map(([label, f]) => (
            <TableRow key={label}>
              <TableCell>{label}</TableCell>
              {f ? (
                <>
                  <TableCell>
                    <Mono>{f.path}</Mono>
                  </TableCell>
                  <TableCell>
                    <Mono>{f.source}</Mono>
                  </TableCell>
                  <TableCell>
                    <Mono>{shortHash(f.sha256, 16)}</Mono>
                  </TableCell>
                </>
              ) : (
                <TableCell colSpan={3}>
                  <NotRecorded what="none used" />
                </TableCell>
              )}
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </Section>
  );
}

export function MigrationNotice({ run }: { run: Run }) {
  if (!run.migrated_from) return null;
  return (
    <StatusChip
      tone="warn"
      label={`migrated from ${run.migrated_from}`}
      srDetail="Older run file converted on read; values were not invented, but newer fields are empty."
      className="mb-2"
    />
  );
}

export function SuiteHeader({ run }: { run: Run }) {
  const { suite, config, environment } = run;
  const vs = suite.variant_set;
  return (
    <Section title="Suite and run" id="suite">
      <div className="grid gap-6 lg:grid-cols-2">
        <KeyValues
          items={[
            ['suite', `${suite.suite_id} v${suite.version}`],
            ['provenance', <Mono key="p">{suite.provenance}</Mono>],
            ['fingerprint', <Mono key="f">{shortHash(suite.fingerprint, 16)}</Mono>],
            ['created', fmtDate(run.created)],
            ['split / seed', `${config.split} / ${config.seed}`],
            [
              'agent under test',
              suite.agent ? (
                <span key="a">
                  <Mono>{suite.agent.kind}</Mono>
                  {suite.agent.spec ? (
                    <>
                      {' '}
                      spec <Mono>{suite.agent.spec}</Mono>
                    </>
                  ) : null}
                </span>
              ) : (
                <NotRecorded what="none (variants not run)" />
              ),
            ],
            ['detection threshold', `|effect| ≥ ${suite.detection_threshold} (pre-declared)`],
            [
              'variants',
              vs ? (
                <span key="v">
                  {suite.variants.length} approved from <Mono>{vs.path}</Mono>;{' '}
                  {vs.manual_interventions} logged interventions by{' '}
                  {vs.actors.join(', ') || 'unknown'}
                </span>
              ) : (
                `${suite.variants.length} (no variant set file)`
              ),
            ],
          ]}
        />
        <KeyValues
          items={[
            ['kestrel', environment.kestrel_version],
            ['python / platform', `${environment.python} / ${environment.platform}`],
            [
              'git commit',
              environment.git_commit ? (
                <Mono key="g">{environment.git_commit.slice(0, 12)}</Mono>
              ) : (
                <NotRecorded key="g" what="not recorded (no git commit for the suite)" />
              ),
            ],
            ['paid API allowed', config.allow_paid_api ? 'yes' : 'no'],
            [
              'metric profile',
              config.metric_profile ? (
                config.metric_profile.name
              ) : (
                <NotRecorded key="m" what="none" />
              ),
            ],
            [
              'pre-registration',
              config.preregistration ? (
                <Mono key="r">{config.preregistration.study_id}</Mono>
              ) : (
                <NotRecorded key="r" what="none" />
              ),
            ],
          ]}
        />
      </div>
    </Section>
  );
}

export function CasesTable({ run }: { run: Run }) {
  return (
    <Section title="Cases" id="cases" description="Held-out cases must not be used for tuning.">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Case</TableHead>
            <TableHead>Split</TableHead>
            <TableHead>Area</TableHead>
            <TableHead>Domain</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {caseRows(run).map(c => (
            <TableRow key={c.case_id}>
              <TableCell>
                <Mono>{c.case_id}</Mono>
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
    </Section>
  );
}

export function DesignerAvailabilityTable({ run }: { run: Run }) {
  const rows = designerAvailability(run);
  return (
    <Section
      title="Designer availability"
      id="designers"
      description="Unsupported or failed designers are listed with their reasons, never dropped."
    >
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Designer</TableHead>
            <TableHead>Kind</TableHead>
            <TableHead>Outcomes</TableHead>
            <TableHead>Reasons (cases)</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map(r => (
            <TableRow key={r.designer} className="align-top">
              <TableCell className="whitespace-normal">
                <Mono>{r.designer}</Mono>
                {r.info ? (
                  <p className="max-w-72 text-xs text-muted-foreground">{r.info.description}</p>
                ) : null}
                {r.info?.requires_paid_api ? (
                  <Badge variant="outline" className="mt-1">
                    needs paid API
                  </Badge>
                ) : null}
              </TableCell>
              <TableCell>{r.info ? <Mono>{r.info.kind}</Mono> : <NotRecorded />}</TableCell>
              <TableCell>
                <div className="flex flex-wrap gap-1">
                  {(['supported', 'unsupported', 'failed', 'import_only'] as const)
                    .filter(s => r.counts[s] > 0)
                    .map(s => (
                      <DesignStatusBadge key={s} status={s} n={r.counts[s]} />
                    ))}
                </div>
              </TableCell>
              <TableCell className="max-w-[40rem] text-sm whitespace-normal">
                {r.reasons.length === 0 ? (
                  <span className="text-muted-foreground">—</span>
                ) : (
                  <ul className="space-y-1">
                    {r.reasons.map(x => (
                      <li key={x.status + x.reason}>
                        {x.status !== 'unsupported' ? (
                          <DesignStatusBadge status={x.status} />
                        ) : null}{' '}
                        {x.reason}{' '}
                        <span className="text-xs text-muted-foreground">
                          (
                          {x.cases.length === run.config.case_ids.length
                            ? 'all cases'
                            : x.cases.join(', ')}
                          )
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </Section>
  );
}

export function AggregationNotice({ run }: { run: Run }) {
  const agg = explicitAggregation(run);
  if (!agg) {
    return (
      <p className="text-sm text-muted-foreground" data-testid="no-combined-score">
        No combined score: this run declares no aggregation policy, so metrics are reported per
        dimension only.
      </p>
    );
  }
  return (
    <Section
      title="Explicit aggregation"
      id="aggregation"
      description="Shown only because the run declares this policy. Weights and inversions are part of the result."
    >
      <JsonBlock value={agg.policy} label="Aggregation policy" />
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Case</TableHead>
            <TableHead>Designer</TableHead>
            <TableHead>Aggregate</TableHead>
            <TableHead>Details</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {agg.values.map(v => (
            <TableRow key={v.case_id + v.designer}>
              <TableCell>
                <Mono>{v.case_id}</Mono>
              </TableCell>
              <TableCell>
                <Mono>{v.designer}</Mono>
              </TableCell>
              <TableCell>
                {v.value === null ? (
                  <StatusChip tone="neutral" label="not computed" />
                ) : (
                  <span className="font-mono tabular-nums">{fmtValue(v.value)}</span>
                )}
              </TableCell>
              <TableCell>
                <Mono>{JSON.stringify(v.extra)}</Mono>
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </Section>
  );
}

export function OverviewTab({ run }: { run: Run }) {
  return (
    <div className="space-y-4">
      <MigrationNotice run={run} />
      <SuiteHeader run={run} />
      <Caveats run={run} />
      <DesignerAvailabilityTable run={run} />
      <CasesTable run={run} />
      <AggregationNotice run={run} />
      <InputsTable run={run} />
    </div>
  );
}
