/**
 * Chat in the right-hand panel. A front end for an agent that works in the workspace (today: a
 * replay of recorded events, in-process LDP, or an optional Pi adapter). It speaks
 * kestrel.chat/v1 only.
 * Two kinds of approval never mix: permission cards let the agent act; scientific approvals are
 * panel buttons, and the protocol has no message for them.
 */
import { useEffect, useRef, useState } from 'react';
import { Badge } from '@feathers/components/badge';
import { Button } from '@feathers/components/button';
import { Label } from '@feathers/components/label';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@feathers/components/select';
import { Textarea } from '@feathers/components/textarea';
import { ActionError } from '@/components/ActionError';
import { LoadErrorPanel } from '@/components/LoadErrorPanel';
import { type ChatMode, type ChatCapabilities } from '@/data';
import { ChatItemView } from './ChatItems';
import { useChat, type UseChat } from './useChat';

export function ChatPanel() {
  const chat = useChat();
  return <ChatPanelView chat={chat} />;
}

export function ChatPanelView({ chat }: { chat: UseChat }) {
  const { caps, capsError, session } = chat;
  if (capsError) return <LoadErrorPanel error={capsError} />;
  if (!caps) return <p className="p-2 text-sm text-muted-foreground">Loading chat…</p>;
  if (caps.engine === null) {
    return (
      <div className="space-y-2 text-sm" data-testid="chat-off">
        <p className="font-medium">Chat is off.</p>
        <p className="text-muted-foreground">
          Start the server with <code>--allow-writes --chat replay</code> for the offline demo (no
          model, recorded events), <code>--chat ldp --allow-chat</code> for Kestrel&apos;s LDP
          engine, or <code>--chat pi --allow-chat</code> for the optional Pi adapter (spends model
          tokens; Pi is not used live in this project).
        </p>
      </div>
    );
  }
  return session ? <Conversation chat={chat} /> : <StartForm chat={chat} caps={caps} />;
}

function StartForm({ chat, caps }: { chat: UseChat; caps: ChatCapabilities }) {
  const [mode, setMode] = useState<ChatMode>('design');
  const [scenario, setScenario] = useState(
    caps.scenarios.includes('normal_turn') ? 'normal_turn' : (caps.scenarios[0] ?? '')
  );
  const [confirmed, setConfirmed] = useState(false);
  const live = caps.engine === 'ldp' || caps.engine === 'pi';
  return (
    <form
      className="space-y-3"
      aria-label="Start a conversation"
      onSubmit={e => {
        e.preventDefault();
        void chat.start({
          mode,
          scenario: live ? undefined : scenario,
          budgetConfirmed: live && confirmed,
        });
      }}
    >
      <p className="flex flex-wrap items-center gap-2 text-sm">
        <Badge variant="outline">
          {live
            ? caps.engine === 'ldp'
              ? 'Live: LDP (LMI model on this machine)'
              : 'Live: Pi (your model account)'
            : 'Replay: recorded, no model'}
        </Badge>
      </p>
      <fieldset className="space-y-1">
        <legend className="text-sm font-medium">Mode</legend>
        <label className="flex gap-2 text-sm">
          <input
            type="radio"
            name="chat-mode"
            checked={mode === 'design'}
            onChange={() => setMode('design')}
          />
          <span>
            <b>Design</b> (default): sees suites and dev variants; cannot see runs or held-out
            variants; can only write proposals.
          </span>
        </label>
        <label className="flex gap-2 text-sm">
          <input
            type="radio"
            name="chat-mode"
            checked={mode === 'analysis'}
            onChange={() => setMode('analysis')}
          />
          <span>
            <b>Analysis</b>: read-only on runs and reports. It sees results, so do not use it to
            design evaluations.
          </span>
        </label>
      </fieldset>
      {!live && caps.scenarios.length > 0 ? (
        <div className="space-y-1">
          <Label htmlFor="chat-scenario">Recorded scenario</Label>
          <Select value={scenario} onValueChange={setScenario}>
            <SelectTrigger id="chat-scenario" className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {caps.scenarios.map(s => (
                <SelectItem key={s} value={s}>
                  {s.replace(/_/g, ' ')}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      ) : null}
      {live ? (
        <div className="space-y-2 rounded-md border border-k-warn bg-warning/15 p-2 text-sm">
          <p>{caps.budget_notice}</p>
          <p className="text-xs">
            Caps: {caps.limits.max_turns} turns, {caps.limits.max_session_minutes} minutes, $
            {caps.limits.max_cost_usd} USD per session.
          </p>
          <label className="flex gap-2">
            <input
              type="checkbox"
              checked={confirmed}
              onChange={e => setConfirmed(e.target.checked)}
            />
            <span>I understand this spends model tokens on my account.</span>
          </label>
        </div>
      ) : null}
      <Button type="submit" size="sm" disabled={chat.starting || (live && !confirmed)}>
        {chat.starting ? 'Starting…' : 'Start conversation'}
      </Button>
      {chat.error ? <ActionError error={chat.error} /> : null}
    </form>
  );
}

function Conversation({ chat }: { chat: UseChat }) {
  const { session, state } = chat;
  const [draft, setDraft] = useState('');
  const end = useRef<HTMLLIElement>(null);
  useEffect(() => {
    end.current?.scrollIntoView?.({ block: 'end' });
  }, [state.items.length]);
  if (!session) return null;
  const pendingPermission = state.items.some(
    i => i.kind === 'permission' && i.resolution === 'pending'
  );
  const assistantName =
    session.engine === 'replay'
      ? 'Assistant (replay)'
      : session.engine === 'ldp'
        ? 'Assistant (LDP)'
        : 'Assistant (Pi)';

  function submit() {
    const text = draft.trim();
    if (!text || state.busy) return;
    setDraft('');
    void chat.send(text);
  }

  return (
    <div className="flex h-full min-h-0 flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <Badge variant="outline">
          {session.live
            ? session.engine === 'ldp'
              ? 'Live (LDP)'
              : 'Live (Pi)'
            : 'Replay (no model)'}
        </Badge>
        <Badge variant={session.mode === 'analysis' ? 'default' : 'outline'}>
          {session.mode === 'analysis' ? 'Analysis mode: sees results, read-only' : 'Design mode'}
        </Badge>
        <Button size="sm" variant="ghost" onClick={chat.reset} className="ml-auto">
          New conversation
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">{session.mode_label}</p>
      <ol
        role="log"
        aria-label="Chat transcript"
        aria-live="polite"
        aria-relevant="additions text"
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- scrollable region must be keyboard-focusable
        tabIndex={0}
        className="min-h-0 flex-1 space-y-2 overflow-auto rounded-md border p-2"
      >
        {state.items.length === 0 ? (
          <li className="text-sm text-muted-foreground">
            Send a message to begin. Replay scenario:{' '}
            <b>{session.scenarios.length ? 'chosen at start' : 'default'}</b>.
          </li>
        ) : null}
        {state.items.map(item => (
          <ChatItemView
            key={item.key}
            item={item}
            assistantName={assistantName}
            onRespond={(id, d) => void chat.respond(id, d)}
          />
        ))}
        <li ref={end} aria-hidden />
      </ol>
      {chat.streamProblem ? (
        <p role="status" className="text-xs text-k-warn">
          {chat.streamProblem}
        </p>
      ) : null}
      {chat.error ? <ActionError error={chat.error} /> : null}
      <form
        className="space-y-1"
        onSubmit={e => {
          e.preventDefault();
          submit();
        }}
      >
        <Label htmlFor="chat-input" className="sr-only">
          Message to the assistant
        </Label>
        <Textarea
          id="chat-input"
          rows={3}
          value={draft}
          placeholder={
            state.busy
              ? pendingPermission
                ? 'Waiting for your permission answer…'
                : 'The assistant is working…'
              : 'Message (Enter to send, Shift+Enter for a new line)'
          }
          readOnly={state.busy}
          aria-busy={state.busy}
          aria-keyshortcuts="Enter"
          onChange={e => setDraft(e.target.value)}
          onKeyDown={e => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              submit();
            }
            if (e.key === 'Escape' && state.busy) void chat.cancel();
          }}
        />
        <div className="flex gap-2">
          <Button type="submit" size="sm" disabled={state.busy || draft.trim() === ''}>
            Send
          </Button>
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={!state.busy}
            aria-keyshortcuts="Escape"
            onClick={() => void chat.cancel()}
          >
            Cancel turn
          </Button>
        </div>
      </form>
    </div>
  );
}
