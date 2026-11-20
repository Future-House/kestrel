import { useMemo } from 'react';
import { Label } from '@feathers/components/label';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@feathers/components/select';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@feathers/components/table';
import { Tabs, TabsList, TabsTrigger } from '@feathers/components/tabs';
import { MetricValue, SummaryValue } from '@/components/MetricValue';
import { StatusChip } from '@/components/StatusChip';
import {
  caseRows,
  casesInSplit,
  dimensionLabel,
  filterMetricGroups,
  metricSummary,
  perCaseMetrics,
  type MetricMeta,
  type Run,
  type SplitFilter,
} from '@/data';

export function StatusLegend() {
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs" aria-label="Legend">
      <span className="text-muted-foreground">Legend:</span>
      <span className="font-mono">0.917</span>
      <span className="text-muted-foreground">computed value</span>
      <StatusChip tone="neutral" label="n/a" />
      <span className="text-muted-foreground">not applicable (not zero)</span>
      <StatusChip tone="info" label="awaiting label" />
      <span className="text-muted-foreground">expert label missing</span>
      <StatusChip tone="bad" label="error" />
      <span className="text-muted-foreground">↑ higher is better / ↓ lower is better</span>
    </div>
  );
}

function MetricHeaderCell({ m }: { m: MetricMeta }) {
  const dir = m.higher_is_better === null ? '' : m.higher_is_better ? '↑' : '↓';
  const dirSr =
    m.higher_is_better === null
      ? 'no direction'
      : m.higher_is_better
        ? 'higher is better'
        : 'lower is better';
  return (
    <TableCell className="align-top whitespace-normal">
      <code className="font-mono">{m.metric_id}</code> <span aria-hidden>{dir}</span>
      <span className="sr-only">({dirSr})</span>
      <div className="text-xs text-muted-foreground">
        {m.tier} / {m.method}
        {m.versions.length > 1 ? (
          <StatusChip tone="warn" label={`versions ${m.versions.join('/')}`} className="ml-1" />
        ) : (
          ` / v${m.versions[0]}`
        )}
      </div>
    </TableCell>
  );
}

function DesignerHeads({ run }: { run: Run }) {
  return (
    <>
      {run.config.designers.map(d => (
        <TableHead key={d} className="align-bottom whitespace-normal">
          <code className="font-mono">{d}</code>
        </TableHead>
      ))}
    </>
  );
}

export function SummaryTables({
  run,
  split,
  keep,
}: {
  run: Run;
  split: SplitFilter;
  keep?: (m: MetricMeta) => boolean;
}) {
  const groups = useMemo(() => {
    const all = metricSummary(run, casesInSplit(run, split));
    return keep ? filterMetricGroups(all, keep) : all;
  }, [run, split, keep]);
  if (casesInSplit(run, split).length === 0)
    return <p className="text-sm">No cases in this split.</p>;
  return (
    <div className="space-y-6">
      {groups.map(g => (
        <div key={g.dimension}>
          <h3 className="mb-2">{dimensionLabel(g.dimension)}</h3>
          <Table aria-label={`${dimensionLabel(g.dimension)} summary`}>
            <TableHeader>
              <TableRow>
                <TableHead>Metric</TableHead>
                <DesignerHeads run={run} />
              </TableRow>
            </TableHeader>
            <TableBody>
              {g.rows.map(r => (
                <TableRow key={r.metric_id}>
                  <MetricHeaderCell m={r} />
                  {run.config.designers.map(d => (
                    <TableCell key={d} className="align-top">
                      {r.cells[d] ? <SummaryValue cell={r.cells[d]} /> : null}
                    </TableCell>
                  ))}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      ))}
    </div>
  );
}

export function PerCaseTables({
  run,
  caseId,
  keep,
}: {
  run: Run;
  caseId: string;
  keep?: (m: MetricMeta) => boolean;
}) {
  const groups = useMemo(() => {
    const all = perCaseMetrics(run, caseId);
    return keep ? filterMetricGroups(all, keep) : all;
  }, [run, caseId, keep]);
  return (
    <div className="space-y-6">
      {groups.map(g => (
        <div key={g.dimension}>
          <h3 className="mb-2">{dimensionLabel(g.dimension)}</h3>
          <Table aria-label={`${dimensionLabel(g.dimension)} for ${caseId}`}>
            <TableHeader>
              <TableRow>
                <TableHead>Metric</TableHead>
                <DesignerHeads run={run} />
              </TableRow>
            </TableHeader>
            <TableBody>
              {g.rows.map(r => (
                <TableRow key={r.metric_id}>
                  <MetricHeaderCell m={r} />
                  {run.config.designers.map(d => (
                    <TableCell key={d} className="align-top">
                      <MetricValue result={r.results[d]} />
                    </TableCell>
                  ))}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      ))}
    </div>
  );
}

const SPLITS: { value: SplitFilter; label: string }[] = [
  { value: 'all', label: 'All' },
  { value: 'dev', label: 'Dev' },
  { value: 'heldout', label: 'Held-out' },
];

function isSplitFilter(v: string): v is SplitFilter {
  return SPLITS.some(s => s.value === v);
}

export function SplitPicker({
  value,
  onChange,
  label,
}: {
  value: SplitFilter;
  onChange: (v: SplitFilter) => void;
  label: string;
}) {
  return (
    <Tabs value={value} onValueChange={v => isSplitFilter(v) && onChange(v)}>
      <span className="text-xs text-muted-foreground" aria-hidden>
        {label}
      </span>
      <TabsList aria-label={label}>
        {SPLITS.map(s => (
          <TabsTrigger key={s.value} value={s.value}>
            {s.label}
          </TabsTrigger>
        ))}
      </TabsList>
    </Tabs>
  );
}

export function CasePicker({
  run,
  value,
  onChange,
  id,
}: {
  run: Run;
  value: string;
  onChange: (v: string) => void;
  id: string;
}) {
  return (
    <div className="flex items-center gap-2">
      <Label htmlFor={id}>Case</Label>
      <Select value={value} onValueChange={onChange}>
        <SelectTrigger id={id} className="min-w-72">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {caseRows(run).map(c => (
            <SelectItem key={c.case_id} value={c.case_id}>
              {c.case_id} ({c.split === 'heldout' ? 'held-out' : 'dev'})
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}
