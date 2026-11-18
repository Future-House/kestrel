import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@feathers/components/table';
import { Section } from '@/components/Layout';
import { StatusChip } from '@/components/StatusChip';
import { graderKindCounts, type Artifact } from '@/data';

export function GradersView({ art }: { art: Artifact }) {
  const rows = graderKindCounts(art);
  const ungraded = rows.filter(r => !r.offline).reduce((a, r) => a + r.n, 0);
  return (
    <Section
      title="Grader kinds"
      id="graders"
      description={
        ungraded
          ? `${ungraded} task(s) need a judge or human: Kestrel records them as ungraded rather than guessing.`
          : 'All tasks are gradable offline by deterministic graders.'
      }
    >
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Kind</TableHead>
            <TableHead className="text-right">Tasks</TableHead>
            <TableHead>Offline</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map(r => (
            <TableRow key={r.kind}>
              <TableCell>
                <code className="font-mono text-xs">{r.kind}</code>
              </TableCell>
              <TableCell className="text-right tabular-nums">{r.n}</TableCell>
              <TableCell>
                {r.offline ? (
                  <StatusChip tone="good" label="deterministic" />
                ) : (
                  <StatusChip tone="warn" label="ungraded offline" />
                )}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </Section>
  );
}
