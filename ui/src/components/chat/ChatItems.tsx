/** Presentational pieces of the chat transcript (safe Markdown for model output; no raw HTML). */
import { useState } from 'react';
import { Button } from '@feathers/components/button';
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from '@feathers/components/collapsible';
import {
  CheckmarkFilled,
  ChevronDown,
  ChevronRight,
  ErrorFilled,
  WarningAltFilled,
} from '@feathers/icons';
import { href } from '@/app/routing';
import { isWorkspacePath, type ChatItem, type ToolCall, type TurnEndReason } from '@/data';
import { Markdown } from './Markdown';

const TOOL_LABEL: Record<ToolCall['state'], string> = {
  running: 'running',
  done: 'done',
  error: 'failed',
  denied: 'denied',
};
const KIND_LABEL = {
  write: 'Write a file',
  run: 'Run a command',
  network: 'Use the network',
  paid: 'Spend money',
} as const;
const END_LABEL: Record<Exclude<TurnEndReason, 'complete'>, string> = {
  cancelled: 'Turn cancelled',
  error: 'Turn ended with an error',
  turn_cap: 'Turn cap reached',
  session_cap: 'Session cap reached: start a new conversation',
};

function stripLineCount(summary: string | null): string | null {
  if (!summary) return null;
  const trimmed = summary.replace(/\s*\(\d+\s+lines?\)\s*$/i, '').trim();
  if (!trimmed || /^\d+\s+lines?$/i.test(trimmed)) return null;
  return trimmed;
}

function ToolStateIcon({ state }: { state: ToolCall['state'] }) {
  switch (state) {
    case 'running':
      return (
        <span
          className="inline-block size-3 shrink-0 animate-spin rounded-full border-[1.5px] border-k-info border-t-transparent motion-reduce:animate-none"
          aria-hidden
        />
      );
    case 'done':
      return <CheckmarkFilled className="size-3 shrink-0 text-k-good" aria-hidden />;
    case 'error':
      return <ErrorFilled className="size-3 shrink-0 text-k-bad" aria-hidden />;
    case 'denied':
      return <WarningAltFilled className="size-3 shrink-0 text-k-warn" aria-hidden />;
  }
}

export function ChatItemView({
  item,
  onRespond,
}: {
  item: ChatItem;
  onRespond: (id: string, decision: 'allow' | 'deny') => void;
}) {
  switch (item.kind) {
    case 'user':
      return (
        <li>
          <div className="ml-6 rounded-md border bg-card px-3 py-2 text-sm whitespace-pre-wrap">
            {item.text}
          </div>
        </li>
      );
    case 'assistant':
      return (
        <li className="mr-6 text-sm">
          <Markdown text={item.text} />
          {item.streaming ? <span className="sr-only">(still writing)</span> : null}
        </li>
      );
    case 'tool':
      return (
        <li>
          <ToolCallCard call={item.call} />
        </li>
      );
    case 'permission':
      return (
        <li>
          <PermissionCard item={item} onRespond={onRespond} />
        </li>
      );
    case 'files':
      return (
        <li>
          <section
            aria-label="Files touched"
            className="rounded-md border border-dashed px-3 py-2 text-sm"
          >
            <p className="font-medium">Files touched</p>
            <ul className="list-disc pl-5">
              {item.paths.map(p => (
                <li key={p} className="font-mono text-xs break-all">
                  {isWorkspacePath(p) ? (
                    <a className="underline" href={href({ name: 'ws_diff', path: p })}>
                      {p}
                    </a>
                  ) : (
                    <span title="Not a workspace file; not linked">{p}</span>
                  )}
                </li>
              ))}
            </ul>
            <p className="text-xs text-muted-foreground">Open one to see what changed.</p>
          </section>
        </li>
      );
    case 'error':
      return (
        <li>
          <div
            role="alert"
            className="rounded-md border border-l-8 border-k-bad bg-card px-3 py-2 text-sm"
          >
            <p className="font-bold">Chat error ({item.code})</p>
            <p>{item.message}</p>
            {item.recoverable ? (
              <p className="text-xs text-muted-foreground">You can send another message.</p>
            ) : null}
          </div>
        </li>
      );
    case 'turn_end':
      if (item.reason === 'complete') return null;
      return (
        <li aria-label={END_LABEL[item.reason]}>
          <p className="border-t pt-1 text-center text-xs text-muted-foreground">
            {END_LABEL[item.reason]}
          </p>
        </li>
      );
  }
}

export function ToolCallCard({ call }: { call: ToolCall }) {
  const [open, setOpen] = useState(false);
  const result = stripLineCount(call.result_summary);
  return (
    <section
      aria-label={`Tool call ${call.name}`}
      data-state={call.state}
      className="rounded border bg-muted/30 text-xs"
    >
      <Collapsible open={open} onOpenChange={setOpen}>
        <CollapsibleTrigger asChild>
          <button
            type="button"
            className="flex w-full items-center gap-1.5 px-2 py-1 text-left transition-colors hover:bg-muted/60"
          >
            {open ? (
              <ChevronDown className="size-3 shrink-0 text-muted-foreground" aria-hidden />
            ) : (
              <ChevronRight className="size-3 shrink-0 text-muted-foreground" aria-hidden />
            )}
            <ToolStateIcon state={call.state} />
            <span className="shrink-0 font-mono font-semibold">{call.name}</span>
            {!open && call.args_summary ? (
              <span className="min-w-0 flex-1 truncate font-mono text-muted-foreground">
                {call.args_summary}
              </span>
            ) : (
              <span className="flex-1" />
            )}
            {call.state !== 'done' ? (
              <span className="shrink-0 text-[11px] text-muted-foreground">
                {TOOL_LABEL[call.state]}
              </span>
            ) : (
              <span className="sr-only">{TOOL_LABEL[call.state]}</span>
            )}
          </button>
        </CollapsibleTrigger>
        <CollapsibleContent>
          <div className="space-y-1 border-t px-2.5 py-1.5">
            {call.args_summary ? (
              <p className="font-mono text-xs break-all whitespace-pre-wrap">{call.args_summary}</p>
            ) : null}
            {result ? (
              <p className="text-xs break-words whitespace-pre-wrap text-muted-foreground">
                {result}
              </p>
            ) : !call.args_summary ? (
              <p className="text-xs text-muted-foreground">{TOOL_LABEL[call.state]}</p>
            ) : null}
          </div>
        </CollapsibleContent>
      </Collapsible>
    </section>
  );
}

export function PermissionCard({
  item,
  onRespond,
}: {
  item: Extract<ChatItem, { kind: 'permission' }>;
  onRespond: (id: string, decision: 'allow' | 'deny') => void;
}) {
  const r = item.request;
  const pending = item.resolution === 'pending';
  const paid = r.kind === 'paid' || r.kind === 'network';
  return (
    <section
      aria-label={`Permission request: ${KIND_LABEL[r.kind]}`}
      data-resolution={item.resolution}
      className="space-y-2 rounded-md border border-l-8 border-k-warn bg-card px-3 py-2 text-sm"
    >
      <p className="font-bold">The assistant asks permission: {KIND_LABEL[r.kind]}</p>
      <p className="font-mono text-xs break-all">{r.summary}</p>
      {r.cost ? (
        <p className="text-xs">
          Cost: {r.cost.description}
          {r.cost.estimate_usd !== null
            ? ` (about $${r.cost.estimate_usd.toFixed(2)})`
            : ' (price unknown)'}
        </p>
      ) : paid ? (
        <p className="text-xs text-muted-foreground">Cost: not stated by the assistant.</p>
      ) : null}
      {pending ? (
        <div className="flex gap-2">
          <Button size="sm" onClick={() => onRespond(r.id, 'allow')}>
            Allow<span className="sr-only"> {KIND_LABEL[r.kind]}</span>
          </Button>
          <Button size="sm" variant="outline" onClick={() => onRespond(r.id, 'deny')}>
            Deny<span className="sr-only"> {KIND_LABEL[r.kind]}</span>
          </Button>
        </div>
      ) : (
        <p className="text-xs font-medium" role="status">
          {item.resolution === 'allowed'
            ? 'You allowed this.'
            : item.resolution === 'denied'
              ? 'You denied this.'
              : 'No answer was given before the turn ended.'}
        </p>
      )}
      <p className="text-xs text-muted-foreground">
        This lets the assistant act. It never approves variants or reviews for you: those are
        buttons in the panels.
      </p>
    </section>
  );
}
