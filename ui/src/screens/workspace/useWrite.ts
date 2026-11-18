import { useCallback, useState } from 'react';

export interface WriteState {
  pending: boolean;
  error: unknown;
}

/** Run one write at a time; keep its error for display; never swallow it. */
export function useWrite(): [
  WriteState,
  <T>(fn: () => Promise<T>) => Promise<T | undefined>,
  () => void,
] {
  const [state, setState] = useState<WriteState>({ pending: false, error: null });
  const run = useCallback(async <T>(fn: () => Promise<T>): Promise<T | undefined> => {
    setState({ pending: true, error: null });
    try {
      const out = await fn();
      setState({ pending: false, error: null });
      return out;
    } catch (error) {
      setState({ pending: false, error });
      return undefined;
    }
  }, []);
  const clear = useCallback(() => setState({ pending: false, error: null }), []);
  return [state, run, clear];
}
