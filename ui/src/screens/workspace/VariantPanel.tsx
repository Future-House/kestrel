/**
 * Variant approval panel: the review-and-approve surface for a variant set. Agents and humans
 * both edit the file; this panel shows who changed what, and only a person's click (stamped with
 * the actor from config) approves or rejects. Guards (validation, logging, sha256 concurrency,
 * agent-session refusal) are enforced by the backend; the UI just reports them.
 */
import { useMemo, useState } from 'react';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@feathers/components/alert-dialog';
import { Badge } from '@feathers/components/badge';
import { Button } from '@feathers/components/button';
import {
  Table,
  TableBody,
  TableCaption,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@feathers/components/table';
import { Timeline, TimelineHeading, TimelineItem } from '@feathers/components/timeline';
import { useFileVersion } from '@/app/eventStore';
import { href } from '@/app/routing';
import { useSession } from '@/app/sessionContext';
import { useResource } from '@/app/useResource';
import { ActionError } from '@/components/ActionError';
import { SplitBadge } from '@/components/Badges';
import { DiffView } from '@/components/DiffView';
import { EmptyState, LoadingBlock, Mono, Section } from '@/components/Layout';
import { LoadErrorPanel } from '@/components/LoadErrorPanel';
import { StatusChip, type ChipTone } from '@/components/StatusChip';
import {
  approveVariants,
  ConflictError,
  DIRECTION_LABEL,
  fetchSnapshotText,
  fetchVariantSet,
  rejectVariants,
  reviewVariants,
  VARIANT_KIND_LABEL,
  type VariantSetView,
} from '@/data';
import { ChangesSince } from './ChangesSince';
import { VariantEditDialog } from './VariantEditDialog';
import { useWrite } from './useWrite';

type Variant = VariantSetView['variant_set']['variants'][number];
type Decision = 'approve' | 'reject' | 'review';

const STATUS_TONE: Record<Variant['status'], ChipTone> = {
  proposed: 'info',
  approved: 'good',
  rejected: 'bad',
};

const ACTION_LABEL: Record<string, string> = {
  approve_variant: 'approved',
  reject_variant: 'rejected',
  edit_variant: 'edited',
};

export function VariantPanel({ path }: { path: string }) {
  const version = useFileVersion(path, `${path}.log.jsonl`);
  const [res, reload] = useResource(`variants|${path}|${version}`, s =>
    fetchVariantSet(path, 'full', s)
  );
  if (res.status === 'loading') return <LoadingBlock label="variant set" />;
  if (res.status === 'error') return <LoadErrorPanel error={res.error} onRetry={reload} />;
  return <VariantPanelView view={res.data} onChanged={reload} />;
}

export function VariantPanelView({
  view,
  onChanged,
}: {
  view: VariantSetView;
  onChanged: () => void;
}) {
  const session = useSession();
  const actor = session?.actor ?? null;
  const canWrite = !!session?.writes_allowed;
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [pending, setPending] = useState<Decision | null>(null);
  const [editing, setEditing] = useState<Variant | null>(null);
  const [write, run, clear] = useWrite();
  const [stale, setStale] = useState<ConflictError | null>(null);
  const variants = view.variant_set.variants;
  const unlogged = new Set(view.pending_unlogged);
  const counts = useMemo(() => {
    const c = { proposed: 0, approved: 0, rejected: 0 };
    variants.forEach(v => (c[v.status] += 1));
    return c;
  }, [variants]);

  const toggle = (id: string) =>
    setSelected(prev => {
      const n = new Set(prev);
      if (n.has(id)) n.delete(id);
      else n.add(id);
      return n;
    });

  async function confirm(kind: Decision) {
    const ids = [...selected];
    const out = await run(() =>
      kind === 'approve'
        ? approveVariants(view.path, view.sha256, ids)
        : kind === 'reject'
          ? rejectVariants(view.path, view.sha256, ids)
          : reviewVariants(view.path, view.sha256)
    );
    if (out) {
      setPending(null);
      setSelected(new Set());
      onChanged();
    }
  }
  // Conflicts get their own dialog (with a diff); everything else stays inline.
  const err = write.error;
  const conflict = err instanceof ConflictError && err.code === 'conflict' ? err : null;
  const showConflict = stale ?? conflict;

  return (
    <div className="space-y-4">
      <header className="space-y-1">
        <h1 className="text-xl font-bold">Variant approval</h1>
        <p className="text-sm text-muted-foreground">
          Agent <Mono>{view.variant_set.agent}</Mono> / proposed by{' '}
          <Mono>{view.variant_set.proposed_by}</Mono> / file <Mono>{view.path}</Mono> /{' '}
          <a className="underline" href={href({ name: 'ws_doc', path: view.path })}>
            raw file
          </a>
        </p>
        {view.variant_set.notes ? <p className="text-sm">{view.variant_set.notes}</p> : null}
      </header>

      <ActorNotice actor={actor} canWrite={canWrite} actorHelp={session?.actor_help ?? null} />

      <p className="rounded-md border border-dashed px-3 py-2 text-sm" data-testid="heldout-note">
        <b>Held-out</b> variants are <b>hidden from designers</b>: they are never shown to
        evaluation designers or to the design-mode chat agent, and may not be used to tune anything.{' '}
        {view.n_heldout} held-out variant{view.n_heldout === 1 ? '' : 's'} in this set.
      </p>

      {unlogged.size > 0 ? (
        <Section
          title="Changes made outside this panel"
          id="unlogged"
          description={`${unlogged.size} variant(s) differ from what the approval log records: ${[...unlogged].join(', ')}. They were edited by an agent, an editor, or the CLI.`}
          actions={
            <Button
              size="sm"
              disabled={!canWrite || !actor || write.pending}
              onClick={() => {
                clear();
                setPending('review');
              }}
            >
              Log as reviewed by me
            </Button>
          }
        >
          <p className="mb-2 text-sm text-muted-foreground">
            Read the diff first. Approving or rejecting is blocked until these are reviewed, so your
            name is never put on changes you have not seen. If a change touches an approved variant,
            that approval no longer covers it and the variant returns to <b>proposed</b>.
          </p>
          <ChangesSince path={view.path} initial="approved" />
        </Section>
      ) : null}

      <Section
        title={`Variants (${variants.length})`}
        id="variants"
        description={`${counts.proposed} proposed / ${counts.approved} approved / ${counts.rejected} rejected. Only approved variants are run.`}
        actions={
          <div className="flex gap-2">
            <Button
              size="sm"
              disabled={!canWrite || !actor || selected.size === 0 || unlogged.size > 0}
              onClick={() => {
                clear();
                setPending('approve');
              }}
            >
              Approve selected ({selected.size})
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={!canWrite || !actor || selected.size === 0 || unlogged.size > 0}
              onClick={() => {
                clear();
                setPending('reject');
              }}
            >
              Reject selected ({selected.size})
            </Button>
          </div>
        }
      >
        {variants.length === 0 ? (
          <EmptyState>No variants in this file yet.</EmptyState>
        ) : (
          <Table aria-label="Variants">
            <TableCaption>
              Expected effect = which capability should move, and in which direction, when the
              variant is applied. Allowed directions depend on the kind and are enforced by the
              backend.
            </TableCaption>
            <TableHeader>
              <TableRow>
                <TableHead className="w-8">
                  <span className="sr-only">Select</span>
                </TableHead>
                <TableHead>Variant</TableHead>
                <TableHead>Kind</TableHead>
                <TableHead>Expected effect</TableHead>
                <TableHead>Split</TableHead>
                <TableHead>Targets</TableHead>
                <TableHead>Status</TableHead>
                <TableHead>
                  <span className="sr-only">Actions</span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {variants.map(v => (
                <TableRow key={v.id} data-variant={v.id}>
                  <TableCell>
                    <input
                      type="checkbox"
                      className="size-4 accent-current"
                      aria-label={`Select ${v.id}`}
                      checked={selected.has(v.id)}
                      onChange={() => toggle(v.id)}
                    />
                  </TableCell>
                  <TableCell className="max-w-72 whitespace-normal">
                    <Mono>{v.id}</Mono>
                    <p className="text-xs text-muted-foreground">{v.description}</p>
                    {unlogged.has(v.id) ? (
                      <Badge variant="outline" className="mt-1">
                        changed outside the panel
                      </Badge>
                    ) : null}
                  </TableCell>
                  <TableCell>{VARIANT_KIND_LABEL[v.kind]}</TableCell>
                  <TableCell className="whitespace-normal">
                    <span className="font-medium">
                      {DIRECTION_LABEL[v.expected_effect.direction]}
                    </span>
                    <br />
                    <span className="text-xs text-muted-foreground">
                      {v.expected_effect.capability ?? 'no capability'}
                    </span>
                  </TableCell>
                  <TableCell className="whitespace-normal">
                    <SplitBadge split={v.split} what="variant" />
                    {v.split === 'heldout' ? (
                      <p className="mt-1 text-xs text-muted-foreground">hidden from designers</p>
                    ) : null}
                  </TableCell>
                  <TableCell className="max-w-48 font-mono text-xs whitespace-normal">
                    {v.targets.length ? v.targets.join(', ') : '—'}
                  </TableCell>
                  <TableCell className="whitespace-normal">
                    <StatusChip tone={STATUS_TONE[v.status]} label={v.status} />
                    {v.approved_by ? (
                      <p className="mt-1 text-xs text-muted-foreground">by {v.approved_by}</p>
                    ) : null}
                  </TableCell>
                  <TableCell>
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={!canWrite || !actor}
                      aria-label={`Edit ${v.id}`}
                      onClick={() => {
                        clear();
                        setEditing(v);
                      }}
                    >
                      Edit
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
        {write.error && !pending && !showConflict ? (
          <div className="mt-3">
            <ActionError error={write.error} />
          </div>
        ) : null}
      </Section>

      <Section
        title="Approval log"
        id="log"
        description="Every approval, rejection and edit is appended to the intervention log next to the file. It is append-only."
      >
        {view.log.length === 0 ? (
          <EmptyState>No decisions have been logged yet.</EmptyState>
        ) : (
          <Timeline aria-label="Approval log" className="space-y-0">
            {[...view.log].reverse().map((e, i) => (
              <TimelineItem key={`${e.timestamp}-${e.target}-${i}`} className="pb-4">
                <TimelineHeading level={3}>
                  <Mono>{e.target}</Mono> {ACTION_LABEL[e.action] ?? e.action}
                </TimelineHeading>
                <p className="text-xs text-muted-foreground">
                  <time dateTime={e.timestamp}>{e.timestamp.slice(0, 19).replace('T', ' ')}Z</time>{' '}
                  / {e.actor}
                  {e.details.status ? ` / now ${String(e.details.status)}` : ''}
                  {e.details.edited_after_proposal ? ' / edited after proposal' : ''}
                </p>
              </TimelineItem>
            ))}
          </Timeline>
        )}
      </Section>

      <Section
        title="Changes since last approved"
        id="changes"
        description="The file as it is now, against the last version a person approved, rejected or reviewed."
      >
        <ChangesSince path={view.path} initial="approved" />
      </Section>

      <DecisionDialog
        kind={pending}
        actor={actor}
        ids={[...selected]}
        file={view.path}
        pending={write.pending}
        error={pending ? write.error : null}
        onCancel={() => setPending(null)}
        onConfirm={k => void confirm(k)}
        unlogged={[...unlogged]}
      />

      <VariantEditDialog
        variant={editing}
        view={view}
        onClose={() => setEditing(null)}
        onSaved={() => {
          setEditing(null);
          onChanged();
        }}
        onConflict={c => {
          setEditing(null);
          setStale(c);
        }}
      />

      <StaleDialog
        conflict={showConflict}
        path={view.path}
        onReload={() => {
          setStale(null);
          clear();
          setPending(null);
          setSelected(new Set());
          onChanged();
        }}
      />
    </div>
  );
}

function ActorNotice({
  actor,
  canWrite,
  actorHelp,
}: {
  actor: string | null;
  canWrite: boolean;
  actorHelp: string | null;
}) {
  if (!canWrite) {
    return (
      <p className="rounded-md border border-dashed px-3 py-2 text-sm" data-testid="readonly-note">
        This server is <b>read-only</b>: you can review but not approve. Restart with{' '}
        <code>kestrel serve --workspace &lt;dir&gt; --allow-writes</code> to enable actions.
      </p>
    );
  }
  if (!actor) {
    return (
      <p role="alert" className="rounded-md border border-k-warn bg-warning/15 px-3 py-2 text-sm">
        <b>No actor configured.</b> Approvals are stamped with your identity and are refused without
        one. {actorHelp ?? 'Run `kestrel config set actor expert:<handle>` and restart.'}
      </p>
    );
  }
  return (
    <p className="text-sm" data-testid="actor-note">
      Decisions are recorded as <Mono>{actor}</Mono> (from <code>~/.kestrel/config.yaml</code>).
    </p>
  );
}

const DECISION_TEXT: Record<Decision, { title: string; action: string; verb: string }> = {
  approve: { title: 'Approve variants', action: 'Approve', verb: 'approved' },
  reject: { title: 'Reject variants', action: 'Reject', verb: 'rejected' },
  review: { title: 'Log outside changes as reviewed', action: 'Log review', verb: 'reviewed' },
};

export function DecisionDialog({
  kind,
  actor,
  ids,
  unlogged,
  file,
  pending,
  error,
  onCancel,
  onConfirm,
}: {
  kind: Decision | null;
  actor: string | null;
  ids: string[];
  unlogged: string[];
  file: string;
  pending: boolean;
  error: unknown;
  onCancel: () => void;
  onConfirm: (k: Decision) => void;
}) {
  const t = kind ? DECISION_TEXT[kind] : null;
  const targets = kind === 'review' ? unlogged : ids;
  return (
    <AlertDialog open={kind !== null} onOpenChange={o => !o && !pending && onCancel()}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{t?.title}</AlertDialogTitle>
          <AlertDialogDescription asChild>
            <div className="space-y-2 text-sm">
              <p>
                This records a scientific judgment <b>as {actor ?? 'nobody (no actor set)'}</b> in
                the intervention log next to <code>{file}</code>. It is append-only: a decision can
                be superseded by a later one, not erased.
              </p>
              <ul className="max-h-40 list-disc overflow-auto pl-5 font-mono text-xs">
                {targets.map(id => (
                  <li key={id}>{id}</li>
                ))}
              </ul>
              {kind === 'approve' ? (
                <p>
                  Approved variants are run against the agent. Held-out variants stay hidden from
                  designers either way.
                </p>
              ) : null}
            </div>
          </AlertDialogDescription>
        </AlertDialogHeader>
        {error ? <ActionError error={error} /> : null}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={pending}>Cancel</AlertDialogCancel>
          <AlertDialogAction
            disabled={pending || !actor || targets.length === 0}
            onClick={e => {
              e.preventDefault(); // stay open until the backend answers
              if (kind) onConfirm(kind);
            }}
          >
            {pending ? 'Recording…' : `${t?.action ?? ''} as ${actor ?? '…'}`}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

/** 409: someone else changed the file. Show what changed; never overwrite. */
export function StaleDialog({
  conflict,
  path,
  onReload,
}: {
  conflict: ConflictError | null;
  path: string;
  onReload: () => void;
}) {
  const [res] = useResource(
    `stale|${path}|${conflict?.expectedSha ?? ''}|${conflict?.currentSha ?? ''}`,
    async s => {
      if (!conflict?.expectedSha || !conflict.currentSha) return null;
      const [mine, current] = await Promise.all([
        fetchSnapshotText(path, conflict.expectedSha, s),
        fetchSnapshotText(path, conflict.currentSha, s).catch(() => null),
      ]);
      return { mine, current };
    }
  );
  return (
    <AlertDialog open={conflict !== null}>
      <AlertDialogContent className="max-w-3xl">
        <AlertDialogHeader>
          <AlertDialogTitle>This file changed while you were looking at it</AlertDialogTitle>
          <AlertDialogDescription>
            Nothing was written. Someone (an agent, an editor, the CLI) saved a newer version.
            Review what changed, reload, and decide again.
          </AlertDialogDescription>
        </AlertDialogHeader>
        {res.status === 'loading' ? <LoadingBlock label="what changed" /> : null}
        {res.status === 'ok' && res.data?.mine !== undefined && res.data.current ? (
          <DiffView
            oldText={res.data.mine}
            newText={res.data.current}
            oldLabel="the version you had"
            newLabel="the current file"
          />
        ) : null}
        {res.status === 'error' || (res.status === 'ok' && !res.data?.current) ? (
          <p className="text-sm text-muted-foreground">
            The diff is not available; reload to see the current file.
          </p>
        ) : null}
        <AlertDialogFooter>
          <AlertDialogAction onClick={onReload}>Reload current version</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
