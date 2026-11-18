import { EmptyState, Section } from '@/components/Layout';
import type { Run } from '@/data';

/** Caveats are structured data in run.json (v3); report.md renders the same list. */
export function Caveats({ run }: { run: Run }) {
  return (
    <Section title="Caveats" id="caveats" description="Recorded in this run's run.json.">
      {run.caveats.length ? (
        <ul className="list-disc space-y-1 pl-5 text-sm">
          {run.caveats.map(c => (
            <li key={c.id} data-caveat={c.id}>
              {c.text}
            </li>
          ))}
        </ul>
      ) : (
        <EmptyState>This run records no caveats.</EmptyState>
      )}
    </Section>
  );
}
