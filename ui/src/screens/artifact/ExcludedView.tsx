import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@feathers/components/table';
import { EmptyState, KeyValues, Mono, NotRecorded, Section } from '@/components/Layout';
import { excludedSummary, type Artifact } from '@/data';

function cell(v: unknown): string {
  if (v === null || v === undefined) return '';
  return typeof v === 'string' ? v : JSON.stringify(v);
}

export function ExcludedView({ art }: { art: Artifact }) {
  const sel = art.selection;
  if (!sel) {
    return (
      <EmptyState>
        No selection procedure recorded: which candidates were considered and why they were excluded
        is unknown.
      </EmptyState>
    );
  }
  const { columns, rows, byReason } = excludedSummary(art);
  return (
    <div className="space-y-4">
      <Section title="Selection procedure" id="selection">
        <KeyValues
          items={[
            ['method', <Mono key="m">{sel.method}</Mono>],
            ['seed', sel.seed === null ? <NotRecorded key="s" /> : String(sel.seed)],
            ...Object.entries(sel.params).map(([k, v]): [string, React.ReactNode] => [
              k,
              <Mono key={k}>{cell(v)}</Mono>,
            ]),
          ]}
        />
      </Section>
      <Section
        title={`Excluded items (${rows.length})`}
        id="excluded"
        description={
          byReason.length
            ? byReason.map(r => `${r.reason} ×${r.n}`).join(' / ')
            : 'The designer recorded no exclusions.'
        }
      >
        {rows.length ? (
          <Table>
            <TableHeader>
              <TableRow>
                {columns.map(c => (
                  <TableHead key={c}>{c}</TableHead>
                ))}
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((r, i) => (
                <TableRow key={i}>
                  {columns.map(c => (
                    <TableCell key={c} className={c === 'reason' ? 'whitespace-normal' : ''}>
                      {c === 'reason' ? (
                        cell(r[c]) || <NotRecorded what="no reason" />
                      ) : (
                        <Mono>{cell(r[c])}</Mono>
                      )}
                    </TableCell>
                  ))}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        ) : (
          <EmptyState>No excluded items recorded.</EmptyState>
        )}
      </Section>
    </div>
  );
}
