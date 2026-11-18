import { Tabs, TabsContent, TabsList, TabsTrigger } from '@feathers/components/tabs';
import { Typography } from '@feathers/components/typography';
import { ArrowLeft } from '@feathers/icons';
import { href, navigate, RUN_TABS, type RunTab } from '@/app/routing';
import { useResource } from '@/app/useResource';
import { LoadingBlock, Mono } from '@/components/Layout';
import { LoadErrorPanel, UnknownFieldsNotice } from '@/components/LoadErrorPanel';
import { ProvenanceBanner } from '@/components/ProvenanceBanner';
import { fetchRun, type Run } from '@/data';
import { ArtifactsTab } from './ArtifactsTab';
import { MetricsTab } from './MetricsTab';
import { OverviewTab } from './OverviewTab';
import { ReportTab } from './ReportTab';
import { VariantsTab } from './VariantsTab';

const TAB_LABEL: Record<RunTab, string> = {
  overview: 'Overview',
  metrics: 'Metrics',
  variants: 'Variant detection',
  artifacts: 'Artifacts',
  report: 'report.md',
};

function isRunTab(v: string): v is RunTab {
  return (RUN_TABS as readonly string[]).includes(v);
}

export function RunView({ run, tab, path }: { run: Run; tab: RunTab; path: string }) {
  return (
    <div className="space-y-4">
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
          {run.suite.suite_id} v{run.suite.version} · <Mono>{path}</Mono>
        </p>
      </div>
      <ProvenanceBanner provenance={run.suite.provenance} />
      <Tabs
        value={tab}
        onValueChange={v => isRunTab(v) && navigate({ name: 'run', runId: run.run_id, tab: v })}
        variant="underlined"
      >
        <TabsList aria-label="Run sections">
          {RUN_TABS.map(t => (
            <TabsTrigger key={t} value={t}>
              {TAB_LABEL[t]}
            </TabsTrigger>
          ))}
        </TabsList>
        <TabsContent value="overview" className="pt-2">
          <OverviewTab run={run} />
        </TabsContent>
        <TabsContent value="metrics" className="pt-2">
          <MetricsTab run={run} />
        </TabsContent>
        <TabsContent value="variants" className="pt-2">
          <VariantsTab run={run} />
        </TabsContent>
        <TabsContent value="artifacts" className="pt-2">
          <ArtifactsTab run={run} />
        </TabsContent>
        <TabsContent value="report" className="pt-2">
          <ReportTab runId={run.run_id} />
        </TabsContent>
      </Tabs>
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
