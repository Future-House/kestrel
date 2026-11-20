import { describe, expect, it } from 'vitest';
import { nestedRows, nodeActivity, traceValue, type ReviewNode } from './runReview';

function node(
  partial: Partial<ReviewNode> & Pick<ReviewNode, 'id' | 'kind' | 'label'>
): ReviewNode {
  return {
    parent: null,
    evidence: [],
    metrics: [],
    usage: null,
    execution: null,
    score: null,
    status: null,
    ...partial,
  };
}

function execution(id: string, usd: number, input = 10, output = 2): ReviewNode['execution'] {
  return {
    execution_id: id,
    association: 'session',
    shared: false,
    created_at: null,
    started_at: null,
    ended_at: null,
    metadata_file: null,
    parent_assertions: [],
    conflicts: [],
    by_model: [],
    input,
    output,
    usd,
  };
}

describe('traceValue', () => {
  it('distinguishes missing readings from recorded zero', () => {
    const parent = node({ id: 'p', kind: 'run', label: 'p' });
    expect(traceValue(parent, 'Provider-reported LLM cost (USD)')).toBeNull();
    expect(
      traceValue({ ...parent, execution: execution('p', 0) }, 'Provider-reported LLM cost (USD)')
    ).toBe(0);
  });
});

describe('nestedRows', () => {
  it('attaches the presentation subtree used for activity', () => {
    const rows = nestedRows([
      node({ id: 'root', kind: 'run', label: 'root' }),
      node({ id: 'msg', kind: 'message', label: 'assistant 0', parent: 'root' }),
      node({ id: 'tool', kind: 'tool_call', label: 'run_cell 0.0', parent: 'msg' }),
    ]);
    expect(rows[0]?.descendants).toBe(2);
    expect(rows[0]?.subtree.map(n => n.id)).toEqual(['msg', 'tool']);
    expect(nodeActivity(rows[0]!.subtree)).toEqual({
      messages: 1,
      toolCalls: 1,
      tools: ['run_cell'],
    });
  });
});
