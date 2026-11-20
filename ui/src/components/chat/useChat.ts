import { useCallback, useEffect, useReducer, useRef, useState } from 'react';
import {
  chatReducer,
  createChatSession,
  fetchChatCapabilities,
  initialChatState,
  sendChat,
  subscribeChat,
  type ChatCapabilities,
  type ChatMode,
  type ChatSessionInfo,
} from '@/data';

export interface UseChat {
  caps: ChatCapabilities | null;
  capsError: unknown;
  session: ChatSessionInfo | null;
  state: ReturnType<typeof chatReducer>;
  starting: boolean;
  /** Last failure of start/send/respond/cancel (shown inline, never swallowed). */
  error: unknown;
  /** Stream trouble (dropped or off-protocol events, reconnects). */
  streamProblem: string | null;
  start: (opts: { mode: ChatMode; scenario?: string; budgetConfirmed?: boolean }) => Promise<void>;
  send: (text: string) => Promise<void>;
  respond: (id: string, decision: 'allow' | 'deny') => Promise<void>;
  cancel: () => Promise<void>;
  reset: () => void;
}

export function useChat(): UseChat {
  const [caps, setCaps] = useState<ChatCapabilities | null>(null);
  const [capsError, setCapsError] = useState<unknown>(null);
  const [session, setSession] = useState<ChatSessionInfo | null>(null);
  const [state, dispatch] = useReducer(chatReducer, initialChatState);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [streamProblem, setStreamProblem] = useState<string | null>(null);
  const sid = useRef<string | null>(null);
  const startInflight = useRef<Promise<void> | null>(null);
  const nextPending = useRef(0);

  useEffect(() => {
    const ctrl = new AbortController();
    fetchChatCapabilities(ctrl.signal).then(setCaps, e => {
      if (!ctrl.signal.aborted) setCapsError(e);
    });
    return () => ctrl.abort();
  }, []);

  useEffect(() => {
    if (!session) return;
    return subscribeChat(
      session.session_id,
      event => {
        setStreamProblem(null);
        dispatch({ type: 'event', event });
      },
      setStreamProblem
    );
  }, [session]);

  const start: UseChat['start'] = useCallback(async opts => {
    if (sid.current) return;
    if (startInflight.current) {
      await startInflight.current;
      return;
    }
    setStarting(true);
    setError(null);
    const work = (async () => {
      try {
        const info = await createChatSession(opts);
        sid.current = info.session_id;
        setSession(info);
      } catch (e) {
        setError(e);
      } finally {
        setStarting(false);
      }
    })();
    startInflight.current = work;
    try {
      await work;
    } finally {
      if (startInflight.current === work) startInflight.current = null;
    }
  }, []);

  const guard = useCallback(async (fn: () => Promise<void>) => {
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(e);
    }
  }, []);

  return {
    caps,
    capsError,
    session,
    state,
    starting,
    error,
    streamProblem,
    start,
    send: text => {
      const id = `pending-${nextPending.current++}`;
      dispatch({ type: 'send_pending', id, text });
      return guard(async () => {
        try {
          if (!sid.current) {
            await start({ mode: 'workspace', budgetConfirmed: true });
          }
          if (sid.current) await sendChat(sid.current, { type: 'user_message', text });
          else dispatch({ type: 'send_failed', id });
        } catch (e) {
          dispatch({ type: 'send_failed', id });
          throw e;
        }
      });
    },
    respond: (id, decision) =>
      guard(async () => {
        if (!sid.current) return;
        // Mark it answered first: the engine may finish the turn (and the stream deliver
        // turn_end) before this POST returns, and an answered card must not read "expired".
        dispatch({ type: 'permission_sent', id, decision });
        try {
          await sendChat(sid.current, { type: 'permission_response', id, decision });
        } catch (e) {
          dispatch({ type: 'permission_failed', id });
          throw e;
        }
      }),
    cancel: () =>
      guard(async () => {
        if (sid.current) await sendChat(sid.current, { type: 'cancel' });
      }),
    reset: () => {
      sid.current = null;
      startInflight.current = null;
      setSession(null);
      setError(null);
      setStarting(false);
      dispatch({ type: 'reset' });
    },
  };
}
