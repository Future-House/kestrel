import { useEffect, useMemo, type ReactNode } from 'react';
import { subscribeEvents } from '@/data';
import { EventStore, EventsCtx } from './eventStore';

export function EventsProvider({
  enabled,
  children,
  store: given,
}: {
  enabled: boolean;
  children: ReactNode;
  store?: EventStore;
}) {
  const store = useMemo(() => given ?? new EventStore(), [given]);
  useEffect(() => {
    if (!enabled || given) return;
    return subscribeEvents(
      e => store.push(e),
      m => store.problem(m)
    );
  }, [enabled, store, given]);
  return <EventsCtx.Provider value={store}>{children}</EventsCtx.Provider>;
}
