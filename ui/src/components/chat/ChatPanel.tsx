/**
 * Live workspace chat over kestrel.chat/v1.
 * Two kinds of approval never mix: permission cards let the agent act; scientific approvals are
 * panel buttons, and the protocol has no message for them.
 */
/* eslint-disable react-refresh/only-export-components -- session context is bound to this panel */
import {
  createContext,
  Fragment,
  useContext,
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type ReactNode,
} from 'react';
import { Button } from '@feathers/components/button';
import { Label } from '@feathers/components/label';
import { Popover, PopoverContent, PopoverTrigger } from '@feathers/components/popover';
import { Textarea } from '@feathers/components/textarea';
import { Add, Attachment, Chat, Download, Send, StopFilled } from '@feathers/icons';
import { ActionError } from '@/components/ActionError';
import { LoadErrorPanel } from '@/components/LoadErrorPanel';
import {
  fetchChatArchive,
  fetchChatArchives,
  fetchChatTrace,
  formatChatExport,
  MAX_CHAT_UPLOAD_BYTES,
  uploadChatFile,
  type ChatArchiveInfo,
} from '@/data';
import { ChatItemView } from './ChatItems';
import { useChat, type UseChat } from './useChat';

const ChatCtx = createContext<UseChat | null>(null);

export function ChatSessionProvider({ children }: { children: ReactNode }) {
  const chat = useChat();
  return <ChatCtx.Provider value={chat}>{children}</ChatCtx.Provider>;
}

export function useChatSession(): UseChat {
  const chat = useContext(ChatCtx);
  if (!chat) throw new Error('ChatSessionProvider required');
  return chat;
}

export function chatLiveAllowed(chat: UseChat, workspace: boolean): boolean {
  return (
    workspace &&
    !chat.capsError &&
    !!chat.caps?.live_allowed &&
    ['ldp', 'pi'].includes(chat.caps.engine ?? '')
  );
}

const PLACEHOLDER = 'Ask about a run or its results (Enter to send, Shift+Enter for a new line)';

function composeMessage(draft: string, paths: string[]): string {
  const text = draft.trim();
  if (!paths.length) return text;
  const list = paths.map(p => `- ${p}`).join('\n');
  const block = `Attached files (workspace paths):\n${list}`;
  return text ? `${text}\n\n${block}` : block;
}

function downloadText(filename: string, body: string) {
  const a = document.createElement('a');
  a.download = filename;
  if (typeof URL.createObjectURL === 'function') {
    const url = URL.createObjectURL(new Blob([body], { type: 'text/plain;charset=utf-8' }));
    a.href = url;
    a.click();
    URL.revokeObjectURL(url);
    return;
  }
  a.href = `data:text/plain;charset=utf-8,${encodeURIComponent(body)}`;
  a.click();
}

export function ChatToolbar({ chat }: { chat: UseChat; workspace?: boolean }) {
  const hasTranscript = chat.state.items.length > 0;
  const [historyOpen, setHistoryOpen] = useState(false);
  const [archives, setArchives] = useState<ChatArchiveInfo[]>([]);
  useEffect(() => {
    if (!historyOpen) return;
    const ctrl = new AbortController();
    fetchChatArchives(ctrl.signal).then(setArchives, () => {
      if (!ctrl.signal.aborted) setArchives([]);
    });
    return () => ctrl.abort();
  }, [historyOpen]);
  async function exportTrace() {
    let events: unknown[] | undefined;
    if (chat.session) {
      try {
        events = (await fetchChatTrace(chat.session.session_id)).events;
      } catch {
        events = undefined;
      }
    }
    const body = formatChatExport({
      sessionId: chat.session?.session_id,
      engine: chat.session?.engine,
      mode: chat.session?.mode,
      events,
      items: chat.state.items,
    });
    downloadText(`kestrel-chat-${chat.session?.session_id ?? 'local'}.txt`, body);
  }
  async function exportArchive(sessionId: string) {
    const { body } = await fetchChatArchive(sessionId);
    downloadText(`kestrel-chat-${sessionId}.txt`, body);
  }
  async function newConversation() {
    if (chat.state.busy) await chat.cancel();
    chat.reset();
  }
  return (
    <div className="flex items-center">
      <Button
        type="button"
        size="sm"
        variant="ghost"
        className="px-2"
        disabled={!hasTranscript && !chat.state.busy}
        title="New conversation"
        aria-label="New conversation"
        onClick={() => void newConversation()}
      >
        <Add aria-hidden />
      </Button>
      <Popover open={historyOpen} onOpenChange={setHistoryOpen}>
        <PopoverTrigger asChild>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            className="px-2"
            title="Conversation history"
            aria-label="Conversation history"
          >
            <Chat aria-hidden />
          </Button>
        </PopoverTrigger>
        <PopoverContent align="end" className="w-64 p-2">
          {archives.length === 0 ? (
            <p className="px-1 text-xs text-muted-foreground">No saved conversations yet.</p>
          ) : (
            <ul className="max-h-64 space-y-1 overflow-auto">
              {archives.map(row => (
                <li key={row.session_id}>
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    className="h-auto w-full justify-start py-1 font-mono text-xs"
                    onClick={() => void exportArchive(row.session_id)}
                  >
                    {row.session_id}
                  </Button>
                </li>
              ))}
            </ul>
          )}
        </PopoverContent>
      </Popover>
      <Button
        type="button"
        size="sm"
        variant="ghost"
        className="px-2"
        disabled={!hasTranscript}
        title="Export conversation"
        aria-label="Export conversation"
        onClick={() => void exportTrace()}
      >
        <Download aria-hidden />
      </Button>
    </div>
  );
}

export function ChatPanel({ workspace }: { workspace: boolean }) {
  const ctx = useContext(ChatCtx);
  if (ctx) return <ChatPanelView chat={ctx} workspace={workspace} />;
  return <ChatPanelOwn workspace={workspace} />;
}

function ChatPanelOwn({ workspace }: { workspace: boolean }) {
  const chat = useChat();
  return <ChatPanelView chat={chat} workspace={workspace} />;
}

export function ChatPanelView({ chat, workspace = true }: { chat: UseChat; workspace?: boolean }) {
  const { session, state, caps, capsError } = chat;
  const available = chatLiveAllowed(chat, workspace);
  const [draft, setDraft] = useState('');
  const [pending, setPending] = useState<{ path: string; name: string }[]>([]);
  const [uploading, setUploading] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const end = useRef<HTMLLIElement>(null);
  useEffect(() => {
    end.current?.scrollIntoView?.({ block: 'end' });
  }, [state.items.length]);
  const pendingPermission = state.items.some(
    i => i.kind === 'permission' && i.resolution === 'pending'
  );
  const canType = (!!session || available) && !state.busy;
  const canSend =
    canType &&
    !chat.starting &&
    !uploading &&
    composeMessage(
      draft,
      pending.map(p => p.path)
    ) !== '';

  const [uploadError, setUploadError] = useState<unknown>(null);

  function submit() {
    const text = composeMessage(
      draft,
      pending.map(p => p.path)
    );
    if (!text || !canSend) return;
    setDraft('');
    setPending([]);
    void chat.send(text);
  }

  async function attach(e: ChangeEvent<HTMLInputElement>) {
    const files = [...(e.target.files ?? [])];
    e.target.value = '';
    if (!files.length) return;
    setUploading(true);
    setUploadError(null);
    try {
      for (const file of files) {
        if (file.size > MAX_CHAT_UPLOAD_BYTES) {
          throw new Error(`${file.name} exceeds ${MAX_CHAT_UPLOAD_BYTES} bytes`);
        }
        const buf = new Uint8Array(await file.arrayBuffer());
        const saved = await uploadChatFile(file.name, buf);
        setPending(cur => [...cur, { path: saved.path, name: file.name }]);
      }
    } catch (err) {
      setUploadError(err);
    } finally {
      setUploading(false);
    }
  }

  return (
    <div className="flex h-full min-h-0 flex-col gap-2">
      {!workspace ? (
        <p role="status" className="text-xs text-k-warn">
          Start the server with a workspace to use chat.
        </p>
      ) : capsError ? (
        <LoadErrorPanel error={capsError} />
      ) : !caps ? (
        <p role="status" className="text-xs text-muted-foreground">
          Loading chat…
        </p>
      ) : !available && !session ? (
        <p role="status" className="text-xs text-k-warn">
          Live chat is off. Start the server with{' '}
          <code>--allow-writes --chat ldp --allow-chat</code> or configure Pi.
        </p>
      ) : null}
      <ol
        role="log"
        aria-label="Chat transcript"
        aria-live="polite"
        aria-relevant="additions text"
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- scrollable region must be keyboard-focusable
        tabIndex={0}
        className="min-h-0 flex-1 [scrollbar-color:var(--muted-foreground)_var(--card)] space-y-2 overflow-auto rounded-md border p-2"
      >
        {state.items.map(item => {
          const waiting =
            item.kind === 'user' &&
            state.busy &&
            !state.items.some(
              candidate =>
                candidate.turnId === item.turnId &&
                (candidate.kind === 'tool' ||
                  candidate.kind === 'assistant' ||
                  candidate.kind === 'turn_end')
            );
          return (
            <Fragment key={item.key}>
              <ChatItemView item={item} onRespond={(id, d) => void chat.respond(id, d)} />
              {waiting ? (
                <li className="flex items-center px-1 py-1">
                  <span
                    role="status"
                    aria-label="Assistant is working"
                    className="inline-block size-4 animate-spin rounded-full border-2 border-muted-foreground border-t-transparent motion-reduce:animate-none"
                  />
                </li>
              ) : null}
            </Fragment>
          );
        })}
        <li ref={end} aria-hidden />
      </ol>
      {chat.streamProblem ? (
        <p role="status" className="text-xs text-k-warn">
          {chat.streamProblem}
        </p>
      ) : null}
      {chat.error ? <ActionError error={chat.error} /> : null}
      {uploadError ? <ActionError error={uploadError} /> : null}
      {pending.length ? (
        <ul className="flex flex-wrap gap-1 text-xs">
          {pending.map(file => (
            <li key={file.path}>
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="h-auto py-0.5"
                aria-label={`Remove ${file.path}`}
                onClick={() => setPending(cur => cur.filter(p => p.path !== file.path))}
              >
                {file.path}
              </Button>
            </li>
          ))}
        </ul>
      ) : null}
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
        <div className="flex items-end gap-1">
          <Textarea
            id="chat-input"
            rows={3}
            className="min-w-0 flex-1 [scrollbar-color:var(--muted-foreground)_var(--card)] placeholder:text-muted-foreground/60"
            value={draft}
            placeholder={
              state.busy
                ? pendingPermission
                  ? 'Waiting for your permission answer…'
                  : 'The assistant is working…'
                : PLACEHOLDER
            }
            readOnly={!canType}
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
          <div className="flex flex-col gap-1">
            <input
              ref={fileInput}
              type="file"
              multiple
              className="sr-only"
              aria-hidden
              tabIndex={-1}
              onChange={e => void attach(e)}
            />
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="px-2"
              disabled={!(available || session) || state.busy || uploading}
              title="Attach files to uploads/"
              aria-label="Attach files"
              onClick={() => fileInput.current?.click()}
            >
              <Attachment aria-hidden />
            </Button>
            <div className="relative">
              {state.busy ? (
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="px-2"
                  aria-keyshortcuts="Escape"
                  title="Cancel turn"
                  aria-label="Cancel turn"
                  onClick={() => void chat.cancel()}
                >
                  <StopFilled aria-hidden />
                </Button>
              ) : (
                <Button
                  type="submit"
                  size="sm"
                  variant="ghost"
                  className="px-2"
                  disabled={!canSend}
                  title="Send"
                  aria-label="Send"
                >
                  <Send aria-hidden />
                </Button>
              )}
            </div>
          </div>
        </div>
      </form>
    </div>
  );
}
