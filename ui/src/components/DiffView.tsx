/** Read-only line diff. No editor library: a table of lines, with +/- markers (not colour alone). */
import { useMemo, useState } from 'react';
import { Button } from '@feathers/components/button';
import { cn } from '@feathers/lib/utils';
import { diffLines, diffStats, withContext, type DiffRow } from '@/data';

const MARK = { add: '+', del: '−', same: ' ' } as const;
const SR = { add: 'added', del: 'removed', same: 'unchanged' } as const;

export function DiffView({
  oldText,
  newText,
  oldLabel,
  newLabel,
  context = 3,
}: {
  oldText: string;
  newText: string;
  oldLabel: string;
  newLabel: string;
  context?: number;
}) {
  const lines = useMemo(() => diffLines(oldText, newText), [oldText, newText]);
  const stats = useMemo(() => diffStats(lines), [lines]);
  const [expanded, setExpanded] = useState(false);
  const rows: DiffRow[] = useMemo(
    () => (expanded ? lines : withContext(lines, context)),
    [lines, context, expanded]
  );
  const identical = stats.added === 0 && stats.removed === 0;

  return (
    <figure className="space-y-2" data-testid="diff-view">
      <figcaption className="flex flex-wrap items-center gap-x-3 text-xs text-muted-foreground">
        <span>
          <span className="font-medium text-foreground">{oldLabel}</span> →{' '}
          <span className="font-medium text-foreground">{newLabel}</span>
        </span>
        <span aria-label={`${stats.added} lines added, ${stats.removed} removed`}>
          +{stats.added} −{stats.removed}
        </span>
      </figcaption>
      {identical ? (
        <p className="rounded-md border border-dashed p-3 text-sm text-muted-foreground">
          No differences between these two versions.
        </p>
      ) : (
        <div
          role="region"
          aria-label={`Diff: ${oldLabel} to ${newLabel}`}
          // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- scrollable region must be keyboard-focusable
          tabIndex={0}
          className="max-h-[28rem] overflow-auto rounded-md border bg-card font-mono text-xs"
        >
          <table className="w-full border-collapse">
            <tbody>
              {rows.map((r, i) =>
                r.op === 'gap' ? (
                  <tr key={`g${i}`}>
                    <td
                      colSpan={4}
                      className="bg-muted px-2 py-1 text-center text-muted-foreground"
                    >
                      {r.hidden} unchanged line{r.hidden === 1 ? '' : 's'} hidden
                    </td>
                  </tr>
                ) : (
                  <tr
                    key={`${r.oldNo}-${r.newNo}-${i}`}
                    data-op={r.op}
                    className={cn(
                      r.op === 'add' && 'bg-k-good/15',
                      r.op === 'del' && 'bg-k-bad/15'
                    )}
                  >
                    <td className="w-10 px-2 text-right text-muted-foreground select-none">
                      {r.oldNo ?? ''}
                    </td>
                    <td className="w-10 px-2 text-right text-muted-foreground select-none">
                      {r.newNo ?? ''}
                    </td>
                    <td className="w-5 px-1 text-center font-bold select-none" aria-hidden>
                      {MARK[r.op]}
                    </td>
                    <td className="pr-2 break-all whitespace-pre-wrap">
                      <span className="sr-only">{SR[r.op]}: </span>
                      {r.text || ' '}
                    </td>
                  </tr>
                )
              )}
            </tbody>
          </table>
        </div>
      )}
      {!identical && lines.some(l => l.op === 'same') ? (
        <Button size="sm" variant="ghost" onClick={() => setExpanded(e => !e)}>
          {expanded ? 'Collapse unchanged lines' : 'Show the whole file'}
        </Button>
      ) : null}
    </figure>
  );
}
