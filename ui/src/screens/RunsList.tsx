import { Badge } from '@feathers/components/badge';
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
import { ProvenanceBadge } from '@/components/Badges';
import { EmptyState, LoadingBlock, Mono, NotRecorded } from '@/components/Layout';
import { LoadErrorPanel, UnknownFieldsNotice } from '@/components/LoadErrorPanel';
import { StatusChip } from '@/components/StatusChip';
import { fetchRuns, fmtDate, RUNS_DIR, type RunSummary } from '@/data';

export function RunsTable({ runs }: { runs: RunSummary[] }) {
  return (
    <Table>
      <TableCaption>
        Runs found under the API&apos;s runs directory, newest first. Broken runs are listed with
        their error.
      </TableCaption>
      <TableHeader>
        <TableRow>
          <TableHead>Run</TableHead>
          <TableHead>Created</TableHead>
          <TableHead>Suite</TableHead>
          <TableHead>Provenance</TableHead>
          <TableHead className="text-right">Cases (dev / held-out)</TableHead>
          <TableHead>Designers</TableHead>
          <TableHead>Combined score</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {runs.map(r => (
          <TableRow key={r.run_id}>
            <TableCell className="font-medium">
              {r.error ? (
                <Mono>{r.run_id}</Mono>
              ) : (
                <a
                  className="underline underline-offset-2"
                  href={href({ name: 'run', runId: r.run_id, tab: 'overview' })}
                >
                  <Mono>{r.run_id}</Mono>
                </a>
              )}
            </TableCell>
            {r.error ? (
              <TableCell colSpan={6}>
                <StatusChip tone="bad" label="unreadable" />{' '}
                <span className="text-sm">{r.error}</span>
                {r.schema_version ? (
                  <span className="text-xs text-muted-foreground">
                    {' '}
                    (schema {r.schema_version})
                  </span>
                ) : null}
              </TableCell>
            ) : (
              <>
                <TableCell>{r.created ? fmtDate(r.created) : <NotRecorded />}</TableCell>
                <TableCell>
                  {r.suite_id} <span className="text-muted-foreground">v{r.suite_version}</span>
                </TableCell>
                <TableCell>
                  <ProvenanceBadge provenance={r.provenance} />
                </TableCell>
                <TableCell className="text-right tabular-nums">
                  {r.n_cases} ({r.n_dev_cases} / {r.n_heldout_cases})
                </TableCell>
                <TableCell className="max-w-64 text-sm whitespace-normal">
                  {r.designers.join(', ')}
                </TableCell>
                <TableCell>
                  {r.has_aggregation ? (
                    <Badge variant="outline">explicit policy</Badge>
                  ) : (
                    <span className="text-sm text-muted-foreground">none (by design)</span>
                  )}
                </TableCell>
              </>
            )}
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

export function RunsList() {
  const [res, reload] = useResource('runs', fetchRuns);
  return (
    <div className="space-y-4">
      <Typography variant="h1">Runs</Typography>
      {res.status === 'loading' && <LoadingBlock label="runs" />}
      {res.status === 'error' && <LoadErrorPanel error={res.error} onRetry={reload} />}
      {res.status === 'ok' && (
        <>
          <UnknownFieldsNotice fields={res.data.unknownFields} what="The runs list" />
          {res.data.value.length === 0 ? (
            <EmptyState>
              No runs yet. Create one with{' '}
              <code>
                kestrel bench run --suite examples/design_bench --run-id ui-demo --runs-dir{' '}
                {RUNS_DIR}
              </code>
              .
            </EmptyState>
          ) : (
            <RunsTable runs={res.data.value} />
          )}
        </>
      )}
    </div>
  );
}
