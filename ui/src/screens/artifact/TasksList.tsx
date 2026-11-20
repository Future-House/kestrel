import {
  Accordion,
  AccordionContent,
  AccordionItem,
  AccordionTrigger,
} from '@feathers/components/accordion';
import { SplitBadge } from '@/components/Badges';
import { EmptyState, JsonBlock, KeyValues, Mono, NotRecorded } from '@/components/Layout';
import { StatusChip } from '@/components/StatusChip';
import { OFFLINE_GRADER_KINDS, type Artifact, type EvalTask } from '@/data';

function TaskDetail({ t }: { t: EvalTask }) {
  return (
    <div className="space-y-3 px-2">
      <div>
        <h4 className="mb-1 font-bold">Prompt</h4>
        <p className="whitespace-pre-wrap">{t.prompt}</p>
      </div>
      {Object.keys(t.context).length > 0 ? (
        <div>
          <h4 className="mb-1 font-bold">Context</h4>
          <JsonBlock value={t.context} label="Context" />
        </div>
      ) : null}
      {t.options ? (
        <div>
          <h4 className="mb-1 font-bold">Options</h4>
          <ol className="list-[upper-alpha] pl-6">
            {t.options.map((o, i) => (
              <li key={i}>{o}</li>
            ))}
          </ol>
        </div>
      ) : null}
      <div className="rounded-md border border-dashed p-2">
        <h4 className="mb-1 font-bold">
          Reference{' '}
          <span className="font-normal text-muted-foreground">
            (hidden from the agent under test)
          </span>
        </h4>
        {t.reference === null || t.reference === undefined ? (
          <NotRecorded what="none (graded by rubric/predicate)" />
        ) : (
          <JsonBlock value={t.reference} label="Reference" />
        )}
      </div>
      <KeyValues
        items={[
          [
            'grader',
            <span key="g">
              <Mono>{t.grader.kind}</Mono>{' '}
              {t.grader.preserves_source_semantics === null ? (
                <span className="text-xs text-muted-foreground">(source semantics: unknown)</span>
              ) : (
                <span className="text-xs">
                  (source semantics {t.grader.preserves_source_semantics ? 'preserved' : 'changed'})
                </span>
              )}
            </span>,
          ],
          ['grader params', <JsonBlock key="p" value={t.grader.params} label="Grader params" />],
          ['constructs', t.construct_ids.join(', ') || <NotRecorded key="c" />],
          ['required tools', t.required_tools.join(', ') || 'none'],
          ['tags', t.tags.join(', ') || 'none'],
          [
            'source',
            t.source ? (
              <span key="s">
                <Mono>{t.source.source_id}</Mono> item <Mono>{t.source.original_item_id}</Mono>
                {t.source.transformations.length
                  ? `; transformations: ${t.source.transformations.map(x => x.name).join(', ')}`
                  : '; no transformations'}
              </span>
            ) : (
              <NotRecorded key="s" what="no source lineage" />
            ),
          ],
        ]}
      />
    </div>
  );
}

export function TasksList({ art }: { art: Artifact }) {
  if (art.tasks.length === 0) return <EmptyState>This artifact has no tasks.</EmptyState>;
  return (
    <Accordion type="multiple" className="rounded-md border bg-card">
      {art.tasks.map(t => (
        <AccordionItem key={t.task_id} value={t.task_id}>
          <AccordionTrigger className="px-3">
            <span className="grid flex-1 grid-cols-1 gap-1 md:grid-cols-[11rem_1fr_auto] md:items-center">
              <Mono>{t.task_id}</Mono>
              <span className="line-clamp-1 font-normal">
                <span className="text-muted-foreground">{t.family || 'no family'} / </span>
                {t.prompt}
              </span>
              <span className="flex flex-wrap gap-1">
                {t.split ? <SplitBadge split={t.split} what="task" /> : null}
                <StatusChip
                  tone={OFFLINE_GRADER_KINDS.has(t.grader.kind) ? 'neutral' : 'warn'}
                  label={t.grader.kind}
                />
                <StatusChip tone="neutral" label={t.construct_kind} />
              </span>
            </span>
          </AccordionTrigger>
          <AccordionContent>
            <TaskDetail t={t} />
          </AccordionContent>
        </AccordionItem>
      ))}
    </Accordion>
  );
}
