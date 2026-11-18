import { Tabs, TabsContent, TabsList, TabsTrigger } from '@feathers/components/tabs';
import { Typography } from '@feathers/components/typography';
import { ArrowLeft } from '@feathers/icons';
import { href } from '@/app/routing';
import { useResource } from '@/app/useResource';
import { LoadingBlock, Mono } from '@/components/Layout';
import { LoadErrorPanel, UnknownFieldsNotice } from '@/components/LoadErrorPanel';
import { ProvenanceBanner } from '@/components/ProvenanceBanner';
import { fetchArtifact, type Artifact, type Provenance } from '@/data';
import { ExcludedView } from './ExcludedView';
import { GapsAndReview, GenerationView } from './GapsAndReview';
import { GradersView } from './GradersView';
import { SourcesTable } from './SourcesTable';
import { TasksList } from './TasksList';

const BANNER_ORDER: Provenance[] = ['synthetic_fixture', 'generated'];

export function ArtifactView({
  art,
  path,
  semanticErrors,
  runId,
}: {
  art: Artifact;
  path: string;
  semanticErrors: string[];
  runId: string;
}) {
  const provenances = new Set(art.sources.map(s => s.provenance));
  const excluded = art.selection?.excluded.length ?? 0;
  return (
    <div className="space-y-4">
      <div className="space-y-1">
        <a
          href={href({ name: 'run', runId, tab: 'artifacts' })}
          className="inline-flex items-center gap-1 text-sm text-muted-foreground"
        >
          <ArrowLeft aria-hidden /> Run {runId}
        </a>
        <Typography variant="h1">{art.title || `Artifact for ${art.case_id}`}</Typography>
        <p className="text-sm text-muted-foreground">
          case <Mono>{art.case_id}</Mono> · designer <Mono>{art.generation.designer}</Mono>@
          {art.generation.designer_version} · <Mono>{art.artifact_id}</Mono> · <Mono>{path}</Mono>
        </p>
      </div>
      {BANNER_ORDER.filter(p => provenances.has(p)).map(p => (
        <ProvenanceBanner key={p} provenance={p} />
      ))}
      {semanticErrors.length > 0 ? (
        <section
          aria-label="Validation problems"
          className="rounded-md border border-l-8 border-k-bad bg-card p-3 text-sm"
        >
          <p className="font-bold">
            {semanticErrors.length} referential-integrity problem(s) found by{' '}
            <code>kestrel inspect</code>:
          </p>
          <ul className="list-disc pl-5 font-mono text-xs">
            {semanticErrors.map(e => (
              <li key={e}>{e}</li>
            ))}
          </ul>
        </section>
      ) : null}
      <Tabs defaultValue="tasks" variant="underlined">
        <TabsList aria-label="Artifact sections">
          <TabsTrigger value="tasks">Tasks ({art.tasks.length})</TabsTrigger>
          <TabsTrigger value="graders">Graders</TabsTrigger>
          <TabsTrigger value="sources">Sources ({art.sources.length})</TabsTrigger>
          <TabsTrigger value="excluded">Excluded ({excluded})</TabsTrigger>
          <TabsTrigger value="gaps">Known gaps &amp; review</TabsTrigger>
          <TabsTrigger value="generation">Generation</TabsTrigger>
        </TabsList>
        <TabsContent value="tasks" className="pt-2">
          <TasksList art={art} />
        </TabsContent>
        <TabsContent value="graders" className="pt-2">
          <GradersView art={art} />
        </TabsContent>
        <TabsContent value="sources" className="pt-2">
          <SourcesTable sources={art.sources} />
        </TabsContent>
        <TabsContent value="excluded" className="pt-2">
          <ExcludedView art={art} />
        </TabsContent>
        <TabsContent value="gaps" className="pt-2">
          <GapsAndReview art={art} />
        </TabsContent>
        <TabsContent value="generation" className="pt-2">
          <GenerationView art={art} />
        </TabsContent>
      </Tabs>
    </div>
  );
}

export function ArtifactScreen({
  runId,
  caseId,
  designer,
}: {
  runId: string;
  caseId: string;
  designer: string;
}) {
  const [res, reload] = useResource(`artifact:${runId}/${caseId}/${designer}`, signal =>
    fetchArtifact(runId, caseId, designer, signal)
  );
  if (res.status === 'loading') return <LoadingBlock label="artifact" />;
  if (res.status === 'error') return <LoadErrorPanel error={res.error} onRetry={reload} />;
  return (
    <>
      <UnknownFieldsNotice fields={res.data.unknownFields} what="This artifact" />
      <ArtifactView
        art={res.data.value}
        path={res.data.path}
        semanticErrors={res.data.semanticErrors}
        runId={runId}
      />
    </>
  );
}
