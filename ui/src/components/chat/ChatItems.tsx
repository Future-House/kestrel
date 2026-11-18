/** Presentational pieces of the chat transcript (plain text only: no HTML from the model). */
import { Button } from '@feathers/components/button';
import { cn } from '@feathers/lib/utils';
import { href } from '@/app/routing';
import { StatusChip, type ChipTone } from '@/components/StatusChip';
import { isWorkspacePath, type ChatItem, type ToolCall, type TurnEndReason } from '@/data';

const TOOL_TONE: Record<ToolCall['state'], ChipTone> = {
  running: 'info',
  done: 'good',
  error: 'bad',
  denied: 'warn',
};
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
const END_LABEL: Record<TurnEndReason, string> = {
  complete: 'Turn finished',
  cancelled: 'Turn cancelled',
  error: 'Turn ended with an error',
  turn_cap: 'Turn cap reached',
  session_cap: 'Session cap reached: start a new conversation',
};

export function Bubble({
  who,
  className,
  children,
}: {
  who: string;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <div className={cn('space-y-0.5', className)}>
      <p className="text-xs font-medium text-muted-foreground">{who}</p>
      <div className="rounded-md border bg-card px-3 py-2 text-sm whitespace-pre-wrap">
        {children}
      </div>
    </div>
  );
}

export function ChatItemView({
  item,
  assistantName,
  onRespond,
}: {
  item: ChatItem;
  assistantName: string;
  onRespond: (id: string, decision: 'allow' | 'deny') => void;
}) {
  switch (item.kind) {
    case 'user':
      return (
        <li>
          <Bubble who="You" className="ml-6">
            {item.text}
          </Bubble>
        </li>
      );
    case 'assistant':
      return (
        <li>
          <Bubble who={assistantName} className="mr-6">
            {item.text}
            {item.streaming ? (
              <span className="ml-1 animate-pulse text-muted-foreground" aria-hidden>
                ▍
              </span>
            ) : null}
          </Bubble>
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
  return (
    <section
      aria-label={`Tool call ${call.name}`}
      data-state={call.state}
      className="rounded-md border bg-muted/40 px-3 py-2 text-xs"
    >
      <div className="flex items-center gap-2">
        <span className="font-mono font-bold">{call.name}</span>
        <StatusChip tone={TOOL_TONE[call.state]} label={TOOL_LABEL[call.state]} />
      </div>
      <p className="mt-1 font-mono break-all">{call.args_summary}</p>
      {call.result_summary ? (
        <p className="mt-1 text-muted-foreground">{call.result_summary}</p>
      ) : null}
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
