/** "Changed since …" diff for one workspace file: since last approved, last seen, or previous. */
import { useState } from 'react';
import { Button } from '@feathers/components/button';
import { Label } from '@feathers/components/label';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@feathers/components/select';
import { useFileVersion } from '@/app/eventStore';
import { useResource } from '@/app/useResource';
import { useSession } from '@/app/sessionContext';
import { DiffView } from '@/components/DiffView';
import { LoadErrorPanel } from '@/components/LoadErrorPanel';
import { LoadingBlock } from '@/components/Layout';
import {
  fetchBaseline,
  fetchDoc,
  fetchSnapshotText,
  markSeen,
  type Baseline,
  type DocView,
} from '@/data';

type Against = 'approved' | 'seen' | 'previous';
const LABEL: Record<Against, string> = {
  approved: 'last approved/reviewed version',
  seen: 'last seen version',
  previous: 'previous saved version',
};

interface Loaded {
  doc: DocView;
  baseline: { text: string | null; label: string; ts: string | null };
}

async function load(path: string, against: Against, signal: AbortSignal): Promise<Loaded> {
  const doc = await fetchDoc(path, signal);
  if (against === 'previous') {
    if (!doc.previous) return { doc, baseline: { text: null, label: LABEL.previous, ts: null } };
    const text = await fetchSnapshotText(path, doc.previous.sha256, signal);
    return { doc, baseline: { text, label: LABEL.previous, ts: doc.previous.ts } };
  }
  const b: Baseline = await fetchBaseline(path, against, signal);
  return { doc, baseline: { text: b.text, label: LABEL[against], ts: b.snapshot?.ts ?? null } };
}

export function ChangesSince({ path, initial = 'approved' }: { path: string; initial?: Against }) {
  const [against, setAgainst] = useState<Against>(initial);
  const version = useFileVersion(path);
  const session = useSession();
  const [res, reload] = useResource(`${path}|${against}|${version}`, s => load(path, against, s));
  const [seenMsg, setSeenMsg] = useState<string | null>(null);

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end gap-3">
        <div className="space-y-1">
          <Label htmlFor="diff-against">Compare current file with</Label>
          <Select value={against} onValueChange={v => setAgainst(v as Against)}>
            <SelectTrigger id="diff-against" className="w-72">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {(Object.keys(LABEL) as Against[]).map(k => (
                <SelectItem key={k} value={k}>
                  {LABEL[k]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        {res.status === 'ok' && session?.writes_allowed ? (
          <Button
            size="sm"
            variant="outline"
            onClick={() =>
              markSeen(path, res.data.doc.sha256).then(
                () => {
                  setSeenMsg('Marked this version as seen.');
                  reload();
                },
                (e: unknown) => setSeenMsg(e instanceof Error ? e.message : 'Could not mark seen')
              )
            }
          >
            Mark this version as seen
          </Button>
        ) : null}
        <span role="status" className="text-xs text-muted-foreground">
          {seenMsg}
        </span>
      </div>
      {res.status === 'loading' ? <LoadingBlock label="diff" /> : null}
      {res.status === 'error' ? <LoadErrorPanel error={res.error} onRetry={reload} /> : null}
      {res.status === 'ok' ? (
        res.data.baseline.text === null ? (
          <p className="rounded-md border border-dashed p-3 text-sm text-muted-foreground">
            There is no {res.data.baseline.label} of this file yet, so there is nothing to compare.
            {against === 'approved'
              ? ' Approve, reject or review something in it, or compare with another version.'
              : ''}
          </p>
        ) : (
          <DiffView
            oldText={res.data.baseline.text}
            newText={res.data.doc.text}
            oldLabel={`${res.data.baseline.label}${res.data.baseline.ts ? ` (${res.data.baseline.ts.slice(0, 19)}Z)` : ''}`}
            newLabel="current file"
          />
        )
      ) : null}
    </div>
  );
}
