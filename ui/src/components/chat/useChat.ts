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
    setStarting(true);
    setError(null);
    try {
      const info = await createChatSession(opts);
      sid.current = info.session_id;
      dispatch({ type: 'reset' });
      setSession(info);
    } catch (e) {
      setError(e);
    } finally {
      setStarting(false);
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
    send: text =>
      guard(async () => {
        if (sid.current) await sendChat(sid.current, { type: 'user_message', text });
      }),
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
      setSession(null);
      setError(null);
      dispatch({ type: 'reset' });
    },
  };
}
