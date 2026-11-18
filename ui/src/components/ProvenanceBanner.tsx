import { WarningFilled } from '@feathers/icons';
import { PROVENANCE_LABEL, type Provenance } from '@/data';

const MESSAGES: Partial<Record<Provenance, { title: string; body: string }>> = {
  synthetic_fixture: {
    title: 'Synthetic fixture data: not research results',
    body: 'Cases, task pools, the agent, and its variants were written by Kestrel maintainers to test the infrastructure. Numbers here say nothing about real agents or real evaluation-design systems.',
  },
  generated: {
    title: 'Model-generated tasks',
    body: 'Items were produced by a model. They do not count as ground truth until an expert has reviewed them.',
  },
};

/** Prominent, non-dismissible banner for provenance that must never be mistaken for real data. */
export function ProvenanceBanner({ provenance }: { provenance: Provenance }) {
  const msg = MESSAGES[provenance];
  if (!msg) return null;
  return (
    <section
      aria-label={`Data provenance: ${PROVENANCE_LABEL[provenance]}`}
      data-testid="provenance-banner"
      className="flex gap-3 rounded-md border border-l-8 border-k-warn bg-warning/15 px-4 py-3 text-foreground"
    >
      <WarningFilled className="mt-0.5 size-6 shrink-0 text-k-warn" aria-hidden />
      <div>
        <p className="font-bold">{msg.title}</p>
        <p className="text-sm">{msg.body}</p>
        <p className="mt-1 text-xs text-muted-foreground">
          provenance: <code className="text-xs">{provenance}</code>
        </p>
      </div>
    </section>
  );
}
