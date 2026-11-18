import { useEffect, useState, type ReactNode } from 'react';
import { fetchSession, type Session } from '@/data';
import { SessionCtx, type SessionState } from './sessionContext';

export function SessionProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<SessionState>({ status: 'loading' });
  useEffect(() => {
    let live = true;
    fetchSession().then(
      session => live && setState({ status: 'ok', session }),
      (error: unknown) => live && setState({ status: 'unavailable', error })
    );
    return () => {
      live = false;
    };
  }, []);
  return <SessionCtx.Provider value={state}>{children}</SessionCtx.Provider>;
}

/** Test helper: provide a fixed session. */
export function StaticSession({ session, children }: { session: Session; children: ReactNode }) {
  return <SessionCtx.Provider value={{ status: 'ok', session }}>{children}</SessionCtx.Provider>;
}
