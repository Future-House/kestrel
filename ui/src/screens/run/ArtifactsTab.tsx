import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@feathers/components/table';
import { href } from '@/app/routing';
import { DesignStatusBadge, SplitBadge } from '@/components/Badges';
import { Mono, Section } from '@/components/Layout';
import { artifactRefs, caseRows, type Run } from '@/data';

/** Case × designer matrix: a link where an artifact exists, otherwise the outcome status. */
export function ArtifactsTab({ run }: { run: Run }) {
  const refs = artifactRefs(run);
  const designers = run.config.designers;
  return (
    <Section
      title="Evaluation artifacts"
      id="artifacts"
      description={`${refs.length} artifact(s). Unsupported or failed designers produced none; hover or see Overview for reasons.`}
    >
      <Table aria-label="Artifacts by case and designer">
        <TableHeader>
          <TableRow>
            <TableHead>Case</TableHead>
            {designers.map(d => (
              <TableHead key={d} className="whitespace-normal">
                <code className="font-mono text-xs">{d}</code>
              </TableHead>
            ))}
          </TableRow>
        </TableHeader>
        <TableBody>
          {caseRows(run).map(c => (
            <TableRow key={c.case_id}>
              <TableCell>
                <Mono>{c.case_id}</Mono> <SplitBadge split={c.split} what="case" />
              </TableCell>
              {designers.map(d => {
                const ref = refs.find(r => r.case_id === c.case_id && r.designer === d);
                const outcome = run.outcomes.find(o => o.case_id === c.case_id && o.designer === d);
                return (
                  <TableCell key={d}>
                    {ref ? (
                      <a
                        className="text-sm underline underline-offset-2"
                        href={href({
                          name: 'artifact',
                          runId: run.run_id,
                          caseId: c.case_id,
                          designer: d,
                        })}
                        aria-label={`Open artifact ${c.case_id} by ${d}`}
                      >
                        open
                      </a>
                    ) : outcome ? (
                      <span title={outcome.reason}>
                        <DesignStatusBadge status={outcome.status} />
                      </span>
                    ) : (
                      <span className="text-xs text-muted-foreground">not run</span>
                    )}
                  </TableCell>
                );
              })}
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </Section>
  );
}
