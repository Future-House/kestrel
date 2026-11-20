import { Typography } from '@feathers/components/typography';
import { ArrowLeft } from '@feathers/icons';
import { href, type RunTab } from '@/app/routing';
import { useResource } from '@/app/useResource';
import { LoadingBlock, Mono } from '@/components/Layout';
import { LoadErrorPanel, UnknownFieldsNotice } from '@/components/LoadErrorPanel';
import { fetchRun, type Run } from '@/data';
import { ArtifactsTab } from './ArtifactsTab';
import { EvalTables } from './EvalTables';
import { VariantsTab } from './VariantsTab';

export function RunView({
  run,
  tab,
  path,
  chrome = true,
}: {
  run: Run;
  tab: RunTab;
  path: string;
  chrome?: boolean;
}) {
  return (
    <div className="space-y-4">
      {chrome && (
        <div className="space-y-1">
          <a
            href={href({ name: 'runs' })}
            className="inline-flex items-center gap-1 text-sm text-muted-foreground"
          >
            <ArrowLeft aria-hidden /> All runs
          </a>
          <Typography variant="h1">
            Run <Mono className="text-xl">{run.run_id}</Mono>
          </Typography>
          <p className="text-sm text-muted-foreground">
            {run.suite.suite_id} v{run.suite.version} / <Mono>{path}</Mono>
          </p>
        </div>
      )}
      {tab === 'variants' ? (
        <VariantsTab run={run} />
      ) : tab === 'artifacts' ? (
        <ArtifactsTab run={run} />
      ) : (
        <EvalTables run={run} />
      )}
    </div>
  );
}

export function RunScreen({ runId, tab }: { runId: string; tab: RunTab }) {
  const [res, reload] = useResource(`run:${runId}`, signal => fetchRun(runId, signal));
  if (res.status === 'loading') return <LoadingBlock label={`run ${runId}`} />;
  if (res.status === 'error') return <LoadErrorPanel error={res.error} onRetry={reload} />;
  return (
    <>
      <UnknownFieldsNotice fields={res.data.unknownFields} what="run.json" />
      <RunView run={res.data.value} tab={tab} path={res.data.path} />
    </>
  );
}
