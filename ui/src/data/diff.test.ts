import { describe, expect, it } from 'vitest';
import { diffLines, diffStats, withContext } from './diff';

const ops = (a: string, b: string) => diffLines(a, b).map(l => `${l.op[0]}:${l.text}`);

describe('diffLines', () => {
  it('reports identical text as all same', () => {
    expect(ops('a\nb\n', 'a\nb\n')).toEqual(['s:a', 's:b']);
  });
  it('finds insertions, deletions and replacements', () => {
    expect(ops('a\nb\nc', 'a\nX\nc')).toEqual(['s:a', 'd:b', 'a:X', 's:c']);
    expect(ops('a\nc', 'a\nb\nc')).toEqual(['s:a', 'a:b', 's:c']);
    expect(ops('a\nb\nc', 'a\nc')).toEqual(['s:a', 'd:b', 's:c']);
  });
  it('handles empty sides', () => {
    expect(ops('', 'x')).toEqual(['a:x']);
    expect(ops('x', '')).toEqual(['d:x']);
  });
  it('numbers lines on both sides', () => {
    const l = diffLines('a\nb', 'a\nX\nb');
    expect(l.map(x => [x.oldNo, x.newNo])).toEqual([
      [1, 1],
      [null, 2],
      [2, 3],
    ]);
  });
  it('counts changes and collapses long unchanged runs', () => {
    const old = Array.from({ length: 30 }, (_, i) => `l${i}`).join('\n');
    const next = old.replace('l15', 'CHANGED');
    const lines = diffLines(old, next);
    expect(diffStats(lines)).toEqual({ added: 1, removed: 1 });
    const rows = withContext(lines, 2);
    expect(rows.filter(r => r.op === 'gap')).toHaveLength(2);
    expect(rows.length).toBeLessThan(lines.length);
  });
});
