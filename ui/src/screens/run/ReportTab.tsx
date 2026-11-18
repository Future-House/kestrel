import { useResource } from '@/app/useResource';
import { LoadingBlock } from '@/components/Layout';
import { LoadErrorPanel } from '@/components/LoadErrorPanel';
import { fetchReport } from '@/data';

/** The report as written by the CLI, verbatim (no markdown renderer dependency). */
export function ReportTab({ runId }: { runId: string }) {
  const [res, reload] = useResource(`report:${runId}`, signal => fetchReport(runId, signal));
  if (res.status === 'loading') return <LoadingBlock label="report" />;
  if (res.status === 'error') return <LoadErrorPanel error={res.error} onRetry={reload} />;
  return (
    <pre
      aria-label="report.md"
      className="max-w-full overflow-auto rounded-md border bg-card p-4 font-mono text-xs whitespace-pre"
    >
      {res.data}
    </pre>
  );
}
