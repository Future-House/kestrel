import { useState } from 'react';
import { Button } from '@feathers/components/button';
import { Document as DocumentIcon, Download } from '@feathers/icons';
import { casesInSplit, fetchReport, metricSummary, type Run, type SplitFilter } from '@/data';
import { SplitPicker, SummaryTables } from './MetricsTab';

function csvEscape(value: string) {
  return /[",\n]/.test(value) ? `"${value.replaceAll('"', '""')}"` : value;
}

function toCsv(rows: (string | number | null | undefined)[][]) {
  return rows.map(row => row.map(c => csvEscape(c == null ? '' : String(c))).join(',')).join('\n');
}

function downloadFile(name: string, text: string, type: string) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

function exportSummary(run: Run, split: SplitFilter) {
  const groups = metricSummary(run, casesInSplit(run, split));
  const rows = [
    ['Metric', 'Dimension', 'Designer', 'Mean', 'Computed', 'Evaluated'],
    ...groups.flatMap(g =>
      g.rows.flatMap(r =>
        run.config.designers.map(d => {
          const cell = r.cells[d];
          return [
            r.metric_id,
            g.dimension,
            d,
            cell?.mean ?? '',
            cell?.computed ?? '',
            cell?.total ?? '',
          ];
        })
      )
    ),
  ];
  downloadFile(`${run.run_id}-metrics.csv`, toCsv(rows), 'text/csv;charset=utf-8');
}

export function EvalTables({ run }: { run: Run }) {
  const [split, setSplit] = useState<SplitFilter>('all');
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <SplitPicker value={split} onChange={setSplit} label="Cases" />
        <div className="flex gap-1">
          <Button
            size="icon"
            variant="ghost"
            aria-label="Export table"
            title="Export table"
            onClick={() => exportSummary(run, split)}
          >
            <Download aria-hidden />
          </Button>
          <ExportReportButton runId={run.run_id} />
        </div>
      </div>
      <SummaryTables run={run} split={split} />
    </div>
  );
}

function ExportReportButton({ runId }: { runId: string }) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<unknown>(null);
  return (
    <>
      <Button
        size="icon"
        variant="ghost"
        loading={pending}
        aria-label="Export report.md"
        title="Export report.md"
        onClick={async () => {
          setPending(true);
          setError(null);
          try {
            const text = await fetchReport(runId);
            downloadFile(`${runId}-report.md`, text, 'text/markdown;charset=utf-8');
          } catch (e) {
            setError(e);
          } finally {
            setPending(false);
          }
        }}
      >
        <DocumentIcon aria-hidden />
      </Button>
      {error ? (
        <p role="alert" className="max-w-64 text-sm text-destructive">
          {error instanceof Error ? error.message : String(error)}
        </p>
      ) : null}
    </>
  );
}
