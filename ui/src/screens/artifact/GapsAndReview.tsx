import { JsonBlock, KeyValues, Mono, NotRecorded, Section } from '@/components/Layout';
import { StatusChip } from '@/components/StatusChip';
import { fmtValue, type Artifact } from '@/data';

export function GapsAndReview({ art }: { art: Artifact }) {
  return (
    <div className="space-y-4">
      <Section title="Known gaps (self-reported by the designer)" id="gaps">
        {art.known_gaps.length ? (
          <ul className="list-disc space-y-1 pl-5 text-sm">
            {art.known_gaps.map((g, i) => (
              <li key={i}>{g}</li>
            ))}
          </ul>
        ) : (
          <p className="text-sm">
            None reported.{' '}
            <span className="text-muted-foreground">
              An empty list means the designer reported nothing, not that there are no gaps.
            </span>
          </p>
        )}
      </Section>
      <Section title="Recipe" id="recipe">
        {art.recipe ? (
          <KeyValues
            items={[
              ['recipe', <Mono key="r">{art.recipe.recipe_id}</Mono>],
              ['sha256', <Mono key="h">{art.recipe.sha256}</Mono>],
              [
                'uri',
                art.recipe.uri ? <Mono key="u">{art.recipe.uri}</Mono> : <NotRecorded key="u" />,
              ],
            ]}
          />
        ) : (
          <NotRecorded what="No recipe recorded: this artifact cannot be replayed without its designer." />
        )}
      </Section>
      <Section title="Verifier and review gate" id="review">
        {art.review ? (
          <div className="space-y-2">
            <KeyValues
              items={[
                [
                  'status',
                  <StatusChip
                    key="s"
                    tone={art.review.status === 'rejected' ? 'bad' : 'info'}
                    label={art.review.status}
                  />,
                ],
                ['verifier', <Mono key="v">{art.review.verifier_version}</Mono>],
                ['failed checks', art.review.failed_checks.join(', ') || 'none'],
                ['open items', art.review.open_items.join(', ') || 'none'],
              ]}
            />
            {art.review.decisions.length ? (
              <ul className="text-sm">
                {art.review.decisions.map((d, i) => (
                  <li key={i}>
                    {d.timestamp}: <Mono>{d.actor}</Mono> {d.action} <Mono>{d.target}</Mono>
                  </li>
                ))}
              </ul>
            ) : null}
          </div>
        ) : (
          <NotRecorded what="No review record (verifier/review gate not run for this designer)." />
        )}
      </Section>
    </div>
  );
}

export function GenerationView({ art }: { art: Artifact }) {
  const g = art.generation;
  const opt = (v: number | null, unit = '') =>
    v === null ? <NotRecorded /> : `${fmtValue(v)}${unit}`;
  return (
    <Section title="How this artifact was generated" id="generation">
      <KeyValues
        items={[
          ['designer', <Mono key="d">{`${g.designer}@${g.designer_version}`}</Mono>],
          [
            'models',
            g.models.length ? g.models.join(', ') : 'none recorded (no model, or not reported)',
          ],
          ['prompt ids', g.prompt_ids.length ? g.prompt_ids.join(', ') : 'none'],
          [
            'sampling',
            Object.keys(g.sampling).length ? <JsonBlock key="s" value={g.sampling} /> : 'none',
          ],
          ['wall time', opt(g.wall_time_seconds, ' s')],
          ['cost', g.cost_usd === null ? <NotRecorded key="c" /> : `$${fmtValue(g.cost_usd)}`],
          [
            'manual interventions',
            g.manual_interventions === null ? (
              <NotRecorded key="m" />
            ) : (
              String(g.manual_interventions)
            ),
          ],
          ['notes', g.notes || <NotRecorded key="n" what="none" />],
          ['constructs', art.constructs.map(c => c.name).join(', ') || <NotRecorded key="k" />],
        ]}
      />
    </Section>
  );
}
