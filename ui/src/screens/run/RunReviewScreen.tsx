import { useLayoutEffect, useRef, useState } from 'react';
import { Button } from '@feathers/components/button';
import { Dialog, DialogContent, DialogTitle } from '@feathers/components/dialog';
import { Popover, PopoverContent, PopoverTrigger } from '@feathers/components/popover';
import { TableBody, TableCell, TableHead, TableHeader, TableRow } from '@feathers/components/table';
import {
  ChevronRight,
  Close,
  Document as DocumentIcon,
  ErrorFilled,
  Information,
} from '@feathers/icons';
import { href } from '@/app/routing';
import { useResource } from '@/app/useResource';
import { useRunReview } from '@/app/useRunReview';
import { KeyValues, LoadingBlock, NotRecorded } from '@/components/Layout';
import { LoadErrorPanel } from '@/components/LoadErrorPanel';
import { ApiUnavailableError, DriftError, NotFoundError, WritesDisabledError } from '@/data';
import { fetchRunCatalog, fetchTrajectoryHistory } from '@/data/api';
import { fmtTraceValue } from '@/data/format';
import {
  nestedRows,
  nodeActivity,
  traceMetrics,
  traceScalePosition,
  traceValue,
  visibleRows,
  type ReviewNode,
  type ReviewRow,
  type RunCatalogEntry,
  type RunReview,
  type TraceMetric,
} from '@/data/runReview';
import {
  ReviewTransferControls,
  ReviewTransferStatus,
  useReviewTransfer,
} from './ReviewTransfer';
import { NativeReview } from './NativeReview';

type ActivityItem = NonNullable<ReviewNode['activity']>[number];

type ReviewState = ReturnType<typeof useRunReview>;
const recorded = (n: number | string | null | undefined) =>
  typeof n === 'number' ? fmtTraceValue(n) : (n ?? <NotRecorded />);
const label = (n: ReviewNode) => `${n.kind}: ${n.label}`;
type Row = ReviewRow;
// One level is the 1.5rem control plus the 0.25rem gap, so a child row, including its
// +/−, starts at the parent label.
const TREE_STEP_REM = 1.75;
const tableMetricCols = [
  'Task grade',
  ...traceMetrics.filter(m => m !== 'Task grade'),
] as TraceMetric[];

function BranchToggle({
  row,
  collapsed,
  toggle,
}: {
  row: Row;
  collapsed: boolean;
  toggle: (row: Row) => void;
}) {
  if (!row.descendants) return null;
  const action = `${collapsed ? 'Expand' : 'Collapse'} ${label(row.node)}`;
  return (
    <button
      type="button"
      aria-expanded={!collapsed}
      aria-label={action}
      title={action}
      onClick={e => {
        e.stopPropagation();
        toggle(row);
      }}
      className="inline-flex size-6 shrink-0 items-center justify-center rounded font-mono text-sm leading-none hover:bg-muted"
    >
      <span aria-hidden>{collapsed ? '+' : '−'}</span>
    </button>
  );
}

function describePaneError(error: unknown): { message: string; detail?: string } {
  if (error instanceof ApiUnavailableError) {
    return {
      message: 'Cannot reach the local Kestrel API',
      detail: error.detail || 'Start it with python -m kestrel.api --runs-dir .kestrel/runs',
    };
  }
  if (error instanceof DriftError) {
    return {
      message: `Schema mismatch in ${error.what}`,
      detail: error.issues.slice(0, 5).join('; '),
    };
  }
  if (error instanceof NotFoundError) {
    return { message: error.message };
  }
  if (error instanceof WritesDisabledError) {
    return { message: 'Server is read-only', detail: error.message };
  }
  return { message: error instanceof Error ? error.message : String(error) };
}

function PaneInlineError({
  error,
  onRetry,
  onDismiss,
}: {
  error: unknown;
  onRetry?: () => void;
  onDismiss?: () => void;
}) {
  const { message, detail } = describePaneError(error);
  const full = detail && detail !== message ? `${message}: ${detail}` : message;
  return (
    <div
      role="alert"
      title={full}
      className="flex max-w-full min-w-0 items-center gap-1.5 rounded border border-k-bad/60 bg-card px-2 py-0.5 text-xs text-foreground"
    >
      <ErrorFilled className="size-3.5 shrink-0 text-k-bad" aria-hidden />
      <span className="min-w-0 truncate font-medium">{message}</span>
      {detail && detail !== message ? (
        <span className="hidden min-w-0 truncate text-muted-foreground xl:inline">{detail}</span>
      ) : null}
      {onRetry ? (
        <Button
          type="button"
          size="sm"
          variant="ghost"
          className="h-auto shrink-0 px-1.5 py-0.5 text-xs"
          onClick={onRetry}
        >
          Retry
        </Button>
      ) : null}
      {onDismiss ? (
        <Button
          type="button"
          size="icon"
          variant="ghost"
          className="size-5 shrink-0"
          aria-label="Dismiss error"
          title="Dismiss error"
          onClick={onDismiss}
        >
          <Close className="size-3" aria-hidden />
        </Button>
      ) : null}
    </div>
  );
}

export function RunReviewScreen({ runId }: { runId: string }) {
  const [lite, setLite] = useState(false);
  const [liteOpened, setLiteOpened] = useState(false);
  const [verboseOpened, setVerboseOpened] = useState(false);
  const [liteError, setLiteError] = useState<unknown>(null);
  const review = useRunReview(lite ? null : runId);
  const transfer = useReviewTransfer(runId, lite ? 'lite' : 'verbose');
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(() => new Set());
  const allRows = nestedRows(review.data?.nodes ?? []);
  const rows = visibleRows(allRows, collapsed);
  const position = rows.findIndex(row => row.node.id === review.active?.id);
  const pinned = rows[position];
  const returnFocus = useRef<HTMLElement | null>(null);
  const title = review.data?.nodes[0]?.label ?? runId;

  const paneError: { error: unknown; onRetry?: () => void; onDismiss?: () => void } | null =
    transfer.error
      ? { error: transfer.error, onDismiss: transfer.clearError }
      : lite
        ? liteError
          ? { error: liteError, onDismiss: () => setLiteError(null) }
          : null
        : review.error
          ? { error: review.error, onRetry: review.reload }
          : null;

  function select(node: ReviewNode) {
    returnFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setVerboseOpened(true);
    review.select(node);
  }

  function toggle(row: Row) {
    const id = row.node.id;
    const next = new Set(collapsed);
    if (!next.delete(id)) {
      next.add(id);
      const start = allRows.indexOf(row);
      const selected = allRows.findIndex(r => r.node.id === review.active?.id);
      if (selected > start && selected <= start + row.descendants) review.select(row.node);
    }
    setCollapsed(next);
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2">
      <header className="flex min-w-0 shrink-0 flex-wrap items-center gap-2">
        {(lite || review.data) && (
          <div className="flex min-w-0 shrink items-center gap-0.5">
            <h1 className="min-w-0 truncate text-xl font-semibold" title={title}>
              {title}
            </h1>
            {!lite && <RunDetails review={review} />}
          </div>
        )}
        <div className="flex min-w-0 flex-1 items-center justify-center">
          {paneError ? (
            <PaneInlineError
              error={paneError.error}
              onRetry={paneError.onRetry}
              onDismiss={paneError.onDismiss}
            />
          ) : null}
        </div>
        <div className="ml-auto flex shrink-0 flex-wrap items-center gap-2">
          <ReviewTransferControls transfer={transfer} />
          <div role="group" aria-label="Review view" className="flex gap-1">
            <Button
              size="sm"
              variant={lite ? 'secondary' : 'ghost'}
              aria-pressed={lite}
              onClick={() => {
                setLiteOpened(true);
                setLite(true);
              }}
            >
              Lite
            </Button>
            <Button
              size="sm"
              variant={!lite ? 'secondary' : 'ghost'}
              aria-pressed={!lite}
              onClick={() => setLite(false)}
            >
              Verbose
            </Button>
          </div>
        </div>
      </header>
      <ReviewTransferStatus transfer={transfer} />
      {liteOpened && (
        <div hidden={!lite} className="min-h-0 flex-1 overflow-auto">
          <NativeReview runId={runId} mode="lite" importRevision={transfer.importRevision} onError={setLiteError} />
        </div>
      )}
      {!lite && (review.error ? null : !review.data ? (
        <LoadingBlock label="run review" />
      ) : (
        <TraceTable rows={rows} collapsed={collapsed} toggle={toggle} active={review.active}
          select={select} clear={review.clear} />
      ))}
      {!lite && review.data && !pinned && (
        <p className="shrink-0 text-sm text-muted-foreground">Select a trace record to inspect and review its evidence.</p>
      )}
      {verboseOpened && (
        <NativeReview runId={runId} mode="verbose" importRevision={transfer.importRevision}
          traceSelection={pinned && reviewSources(runId, pinned.node)}
          frame={content => (
            <Dialog open={!lite && !!pinned} onOpenChange={open => { if (!open) review.clear(); }}>
              <DialogContent aria-describedby={undefined}
                className="h-[90dvh] max-w-[calc(100%-1rem)] grid-rows-[auto_minmax(0,1fr)] gap-0 overflow-hidden p-0 sm:max-w-[90vw]"
                onCloseAutoFocus={event => {
                  event.preventDefault();
                  returnFocus.current?.focus();
                }}>
                <header className="flex min-w-0 flex-wrap items-center justify-between gap-2 border-b p-4 pr-12">
                  <div aria-live="polite" className="min-w-0 break-words">
                    <DialogTitle>{pinned ? label(pinned.node) : 'Trace record'}</DialogTitle>
                    <p className="text-sm text-muted-foreground">Trace {position + 1} of {rows.length}</p>
                  </div>
                  <div role="group" aria-label="Trace navigation" className="flex gap-1">
                    <Button size="icon" variant="outline" aria-label="Previous trace" title="Previous trace"
                      disabled={position <= 0} onClick={() => review.select(rows[position - 1]!.node)}>
                      <ChevronRight className="rotate-180" aria-hidden />
                    </Button>
                    <Button size="icon" variant="outline" aria-label="Next trace" title="Next trace"
                      disabled={position + 1 >= rows.length} onClick={() => review.select(rows[position + 1]!.node)}>
                      <ChevronRight aria-hidden />
                    </Button>
                  </div>
                </header>
                <div key={pinned?.node.id} className="min-w-0 space-y-3 overflow-auto p-4">
                  {pinned && <RecordDetails runId={runId} row={pinned} />}
                  {content}
                </div>
              </DialogContent>
            </Dialog>
          )} />
      )}
    </div>
  );
}

function activityText(subtree: readonly ReviewNode[]) {
  const activity = nodeActivity(subtree);
  const parts: string[] = [];
  if (activity.messages) {
    parts.push(`${activity.messages} message${activity.messages === 1 ? '' : 's'}`);
  }
  if (activity.toolCalls) {
    parts.push(
      activity.tools.length && activity.tools.length <= 4
        ? activity.tools.join(', ')
        : `${activity.toolCalls} tool call${activity.toolCalls === 1 ? '' : 's'}`
    );
  }
  return parts.join(' · ');
}

function metricFill(metric: TraceMetric, value: number | null) {
  if (value == null) return undefined;
  const color = `color-mix(in srgb, var(--trace-low) ${100 * (1 - traceScalePosition(metric, value))}%, var(--trace-high))`;
  return {
    backgroundColor: `color-mix(in srgb, ${color} 45%, var(--card))`,
    boxShadow: `inset 3px 0 0 ${color}`,
  };
}

function runMetadataFields(data: RunReview): [string, string][] {
  return Object.entries(data.provenance).filter(
    (entry): entry is [string, string] => entry[1] != null
  );
}

function activityHeading(item: ActivityItem) {
  if (item.kind === 'tool_call') return item.name ? `Tool / ${item.name}` : 'Tool call';
  if (item.kind === 'message') return item.role ? `Message / ${item.role}` : 'Message';
  if (item.kind === 'answer') return 'Agent answer';
  if (item.kind === 'grade') return 'Grader';
  if (item.kind === 'trace') return item.name ? `Trace / ${item.name}` : 'Trace';
  return item.name || item.kind;
}

function recordActivity(node: ReviewNode, subtree: readonly ReviewNode[]): ActivityItem[] {
  return [...(node.activity ?? []), ...subtree.flatMap(child => child.activity ?? [])];
}

function RunDetails({ review }: { review: ReviewState }) {
  const { data } = review;
  if (!data) return null;
  const fields = runMetadataFields(data);
  if (!fields.length) return null;
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button
          size="icon"
          variant="ghost"
          className="size-7 shrink-0"
          aria-label="Run details"
          title="Run details"
        >
          <Information aria-hidden />
        </Button>
      </PopoverTrigger>
      <PopoverContent
        align="start"
        className="max-h-[min(36rem,70vh)] w-96 space-y-4 overflow-y-auto"
        aria-label="Run details"
      >
        <KeyValues items={fields} />
      </PopoverContent>
    </Popover>
  );
}

function TraceTable({
  rows,
  collapsed,
  toggle,
  active,
  select,
  clear,
}: {
  rows: Row[];
  collapsed: ReadonlySet<string>;
  toggle: (row: Row) => void;
  active?: ReviewNode;
  select: ReviewState['select'];
  clear: ReviewState['clear'];
}) {
  return (
    <section
      aria-label="Trace table"
      className="flex min-h-0 flex-1 flex-col gap-2 [--trace-high:#249bff] [--trace-low:var(--color-gray-600)] dark:[--trace-low:var(--color-gray-700)]"
    >
      <div className="min-h-0 flex-1 overflow-auto rounded border" aria-label="Trace records">
        <table className="w-full min-w-max caption-bottom text-sm">
          <TableHeader className="sticky top-0 z-10 bg-card">
            <TableRow>
              {['Record', 'Status', 'Activity', ...tableMetricCols].map(h => (
                <TableHead key={h} scope="col">
                  {h}
                </TableHead>
              ))}
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.map(row => {
              const { node, depth, subtree } = row;
              const selected = active?.id === node.id;
              const activity = activityText(subtree);
              return (
                <TableRow
                  key={node.id}
                  data-state={selected ? 'selected' : undefined}
                  className="cursor-pointer"
                  onClick={event => {
                    if (selected) clear();
                    else {
                      event.currentTarget.querySelector<HTMLButtonElement>('button[aria-pressed]')?.focus();
                      select(node);
                    }
                  }}
                >
                  <TableCell className="whitespace-normal">
                    <div
                      className="flex min-w-48 items-start gap-1"
                      style={{ paddingLeft: `${depth * TREE_STEP_REM}rem` }}
                    >
                      <BranchToggle row={row} collapsed={collapsed.has(node.id)} toggle={toggle} />
                      <button
                        type="button"
                        aria-pressed={selected}
                        className="min-w-0 text-left font-medium"
                        onClick={e => {
                          e.stopPropagation();
                          if (selected) clear();
                          else select(node);
                        }}
                      >
                        {label(node)}
                      </button>
                    </div>
                  </TableCell>
                  <TableCell>{recorded(node.status)}</TableCell>
                  <TableCell className="max-w-72 whitespace-normal text-muted-foreground">
                    {activity}
                  </TableCell>
                  {tableMetricCols.map(m => {
                    const value = traceValue(node, m);
                    return (
                      <TableCell
                        key={m}
                        className="tabular-nums"
                        title={m}
                        style={metricFill(m, value)}
                      >
                        {value == null ? <NotRecorded /> : fmtTraceValue(value)}
                      </TableCell>
                    );
                  })}
                </TableRow>
              );
            })}
          </TableBody>
        </table>
      </div>
    </section>
  );
}

export function RunCatalog({ activeId }: { activeId: string | null }) {
  const [catalog, reload] = useResource('catalog', fetchRunCatalog);
  if (catalog.status === 'loading') return <LoadingBlock label="run catalog" />;
  if (catalog.status === 'error') return <LoadErrorPanel error={catalog.error} onRetry={reload} />;
  if (!catalog.data.length) {
    return (
      <div className="space-y-2">
        <p>No runs in the server’s configured folders.</p>
        <Button size="sm" variant="outline" onClick={reload}>
          Refresh
        </Button>
      </div>
    );
  }
  const root: CatalogDirectory = { folders: new Map(), runs: [] };
  for (const run of catalog.data) {
    let directory = root;
    for (const name of (run.group ?? '').split('/').filter(Boolean)) {
      const child = directory.folders.get(name) ?? { folders: new Map(), runs: [] };
      directory.folders.set(name, child);
      directory = child;
    }
    directory.runs.push(run);
  }
  return (
    <nav aria-label="Run catalog">
      <CatalogEntries
        directory={root}
        path=""
        activeId={activeId}
        activeGroup={catalog.data.find(run => run.run_id === activeId)?.group ?? ''}
      />
    </nav>
  );
}

type CatalogDirectory = { folders: Map<string, CatalogDirectory>; runs: RunCatalogEntry[] };
type CatalogProps = {
  directory: CatalogDirectory;
  path: string;
  activeId: string | null;
  activeGroup: string;
};

function CatalogEntries({ directory, path, activeId, activeGroup }: CatalogProps) {
  return (
    <ul className={path ? 'ml-3 border-l pl-2' : undefined}>
      {Array.from(directory.folders, ([name, child]) => (
        <CatalogFolder
          key={name}
          name={name}
          directory={child}
          path={path ? `${path}/${name}` : name}
          activeId={activeId}
          activeGroup={activeGroup}
        />
      ))}
      {directory.runs.map(run => (
        <RunCatalogLink key={run.run_id} run={run} activeId={activeId} />
      ))}
    </ul>
  );
}

function CatalogFolder({ name, ...props }: CatalogProps & { name: string }) {
  const folder = useRef<HTMLDetailsElement>(null);
  const { path, activeGroup, activeId } = props;
  useLayoutEffect(() => {
    if (folder.current && (activeGroup === path || activeGroup.startsWith(`${path}/`))) {
      folder.current.open = true;
    }
  }, [path, activeGroup, activeId]);
  return (
    <li>
      <details ref={folder} className="[&[open]>summary>svg:first-child]:rotate-90">
        <summary
          title={name}
          className="flex cursor-pointer list-none items-center gap-1 rounded px-1 py-1 hover:bg-muted"
        >
          <ChevronRight className="size-3 shrink-0" aria-hidden />
          <svg
            viewBox="0 0 16 16"
            fill="none"
            stroke="currentColor"
            className="size-4 shrink-0 text-muted-foreground"
            aria-hidden="true"
          >
            <path d="M1.5 4.5a1 1 0 0 1 1-1H6l1.5 1.5h6a1 1 0 0 1 1 1v5.5a1 1 0 0 1-1 1h-11a1 1 0 0 1-1-1z" />
          </svg>
          <span className="truncate">{name}</span>
        </summary>
        <CatalogEntries {...props} />
      </details>
    </li>
  );
}

function RunCatalogLink({ run, activeId }: { run: RunCatalogEntry; activeId: string | null }) {
  return (
    <li>
      <a
        className="flex items-center gap-1 rounded py-1 pr-1 pl-5 hover:bg-muted aria-[current=page]:bg-muted aria-[current=page]:font-semibold"
        title={run.label}
        href={href({ name: 'run', runId: run.run_id, tab: 'overview' })}
        aria-current={run.run_id === activeId ? 'page' : undefined}
      >
        <DocumentIcon className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        <span className="truncate">{run.label}</span>
      </a>
    </li>
  );
}

const ACTIVITY_CAP = 80;

function HistoryPage({ runId, trajectoryId }: { runId: string; trajectoryId: string }) {
  const [offset, setOffset] = useState(0);
  const [page, reload] = useResource(`${runId}/${trajectoryId}/${offset}`, signal =>
    fetchTrajectoryHistory(runId, trajectoryId, offset, signal)
  );
  if (page.status === 'loading') return <LoadingBlock label="trajectory history" />;
  if (page.status === 'error') return <LoadErrorPanel error={page.error} onRetry={reload} />;
  const { states, next_offset: next } = page.data;
  return (
    <section aria-label="Trajectory history" className="space-y-2">
      <div className="flex gap-2">
        <Button size="sm" variant="outline" disabled={!offset} onClick={() => setOffset(offset - 10)}>
          Previous
        </Button>
        <Button size="sm" variant="outline" disabled={next == null} onClick={() => next != null && setOffset(next)}>
          Next
        </Button>
      </div>
      {!states.length && <p>No saved states on this page.</p>}
      {states.map(state => (
        <details key={state.index}>
          <summary>State {state.index + 1} ({state.bytes.toLocaleString()} bytes)</summary>
          {state.preview && <pre className="whitespace-pre-wrap break-words">{state.preview}</pre>}
          {state.truncated && <p>Preview limited; the full state is in the saved provider file.</p>}
        </details>
      ))}
    </section>
  );
}

function reviewSources(runId: string, node: ReviewNode) {
  const sources = new Set<string>();
  const contextSources = new Set<string>();
  for (const evidence of node.evidence) {
    // Match this row's own evidence, rather than binding an annotation to a child or enclosing message.
    const ref = evidence.startsWith('agent_runs/')
      ? `${runId}/${evidence}`
      : evidence.replace(/^Kosmos\//, '');
    if (/#\/results\/\d+$/.test(ref)) {
      sources.add(`${ref}/response`);
      sources.add(`${ref}/response/trace`);
    } else if (!['execution', 'session', 'mentioned execution', 'tool_call'].includes(node.kind)
      || /\/trajectories\/[^/]+\.json$/.test(ref)) {
      sources.add(ref);
      if (/\/trajectories\/[^/]+\.json$/.test(ref) && !ref.endsWith('.history.json')) {
        sources.add(ref.replace(/\.json$/, '.history.json'));
      }
    } else {
      const message = ref.match(/^(.*conversation\.json#\/messages\/\d+)(?:\/|$)/);
      if (message) contextSources.add(message[1]!);
    }
  }
  return { kind: node.kind, sources, contextSources };
}

function RecordDetails({ runId, row }: { runId: string; row: Row }) {
  const [showHistory, setShowHistory] = useState(false);
  const history = row.node.history_trajectory_id;
  const items = recordActivity(row.node, row.subtree);
  const shown = items.slice(0, ACTIVITY_CAP);
  const conflicts = row.node.execution?.conflicts ?? [];
  return (
    <section aria-label="Recorded trace activity" className="min-w-0 space-y-2 text-sm">
      <div className="space-y-3">
        {conflicts.length > 0 && <p>Conflicting usage observations: {conflicts.join(', ')}.</p>}
        {history && (
          <Button size="sm" variant="outline" onClick={() => setShowHistory(!showHistory)}>
            {showHistory ? 'Hide saved history' : 'View saved history'}
          </Button>
        )}
        {history && showHistory && <HistoryPage runId={runId} trajectoryId={history} />}
        {shown.length === 0 ? (
          <p className="text-muted-foreground">
            No message, tool call, or agent output is attached to this record.
          </p>
        ) : (
          <ol className="space-y-3">
            {shown.map((item, i) => (
              <li key={i} className="min-w-0">
                <p className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
                  {activityHeading(item)}
                </p>
                <pre className="mt-1 font-mono text-xs break-words whitespace-pre-wrap">
                  {item.text}
                </pre>
              </li>
            ))}
          </ol>
        )}
        {items.length > shown.length && (
          <p className="text-muted-foreground">
            {items.length - shown.length} further steps are on child rows.
          </p>
        )}
      </div>
    </section>
  );
}
