/** Server capabilities (writes, actor, chat) loaded once; every write screen reads it. */
import { createContext, useContext } from 'react';
import type { Session } from '@/data';

export type SessionState =
  | { status: 'loading' }
  | { status: 'ok'; session: Session }
  | { status: 'unavailable'; error: unknown };

export const SessionCtx = createContext<SessionState>({ status: 'loading' });

export function useSessionState(): SessionState {
  return useContext(SessionCtx);
}

/** The session if loaded, else null (screens must handle both). */
export function useSession(): Session | null {
  const s = useContext(SessionCtx);
  return s.status === 'ok' ? s.session : null;
}
