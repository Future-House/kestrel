import { useCallback, useEffect, useState } from 'react';

export type Resource<T> =
  { status: 'loading' } | { status: 'ok'; data: T } | { status: 'error'; error: unknown };

/** Fetch on mount / when `key` changes; aborts stale requests. `reload` refetches. */
export function useResource<T>(
  key: string,
  load: (signal: AbortSignal) => Promise<T>
): [Resource<T>, () => void] {
  const [state, setState] = useState<Resource<T>>({ status: 'loading' });
  const [nonce, setNonce] = useState(0);
  // `load` is expected to be derived from `key`; keying on it avoids refetch loops.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const stableLoad = useCallback(load, [key]);

  useEffect(() => {
    const ctrl = new AbortController();
    setState({ status: 'loading' });
    stableLoad(ctrl.signal).then(
      data => {
        if (!ctrl.signal.aborted) setState({ status: 'ok', data });
      },
      (error: unknown) => {
        if (!ctrl.signal.aborted) setState({ status: 'error', error });
      }
    );
    return () => ctrl.abort();
  }, [stableLoad, nonce]);

  const reload = useCallback(() => setNonce(n => n + 1), []);
  return [state, reload];
}
