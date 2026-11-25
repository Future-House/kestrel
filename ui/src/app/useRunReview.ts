import { useState } from 'react';
import { fetchRunReview } from '@/data/api';
import type { ReviewNode } from '@/data/runReview';
import { useResource } from './useResource';

export function useRunReview(runId: string | null) {
  const [state, reload] = useResource(runId ?? '', async signal =>
    runId ? fetchRunReview(runId, signal) : null
  );
  const [selection, setSelection] = useState<{ runId: string; node: string } | null>(null);
  const data = state.status === 'ok' && state.data?.run_id === runId ? state.data : null;
  const active = data?.nodes.find(n => selection?.runId === runId && n.id === selection.node);
  return {
    data,
    active,
    error: state.status === 'error' ? state.error : null,
    reload,
    select: (node: ReviewNode) => {
      if (runId) setSelection({ runId, node: node.id });
    },
    clear: () => setSelection(null),
  };
}
