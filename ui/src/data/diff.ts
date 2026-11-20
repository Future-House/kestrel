/**
 * Minimal line diff (LCS) for the read-only diff view. No dependency, no editor library.
 * Inputs are small config files (YAML/JSON), so O(n*m) with common prefix/suffix trimming is fine;
 * past a size cap we fall back to a coarse "all removed / all added" diff instead of freezing.
 */
export type DiffOp = 'same' | 'add' | 'del';
export interface DiffLine {
  op: DiffOp;
  text: string;
  /** 1-based line numbers in the old/new text (null where the line does not exist). */
  oldNo: number | null;
  newNo: number | null;
}

const MAX_CELLS = 4_000_000;

function split(text: string): string[] {
  if (text === '') return [];
  const lines = text.split('\n');
  if (lines[lines.length - 1] === '') lines.pop();
  return lines;
}

export function diffLines(oldText: string, newText: string): DiffLine[] {
  const a = split(oldText);
  const b = split(newText);
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) start++;
  let endA = a.length;
  let endB = b.length;
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) {
    endA--;
    endB--;
  }
  const out: DiffLine[] = [];
  for (let i = 0; i < start; i++) out.push({ op: 'same', text: a[i]!, oldNo: i + 1, newNo: i + 1 });

  const midA = a.slice(start, endA);
  const midB = b.slice(start, endB);
  const n = midA.length;
  const m = midB.length;
  if (n * m > MAX_CELLS) {
    midA.forEach((t, i) => out.push({ op: 'del', text: t, oldNo: start + i + 1, newNo: null }));
    midB.forEach((t, i) => out.push({ op: 'add', text: t, oldNo: null, newNo: start + i + 1 }));
  } else {
    // lcs[i][j] = LCS length of midA[i:], midB[j:]
    const lcs: Uint32Array[] = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
    for (let i = n - 1; i >= 0; i--) {
      for (let j = m - 1; j >= 0; j--) {
        lcs[i]![j] =
          midA[i] === midB[j]
            ? lcs[i + 1]![j + 1]! + 1
            : Math.max(lcs[i + 1]![j]!, lcs[i]![j + 1]!);
      }
    }
    let i = 0;
    let j = 0;
    while (i < n || j < m) {
      if (i < n && j < m && midA[i] === midB[j]) {
        out.push({ op: 'same', text: midA[i]!, oldNo: start + i + 1, newNo: start + j + 1 });
        i++;
        j++;
      } else if (j < m && (i === n || lcs[i]![j + 1]! > lcs[i + 1]![j]!)) {
        out.push({ op: 'add', text: midB[j]!, oldNo: null, newNo: start + j + 1 });
        j++;
      } else {
        out.push({ op: 'del', text: midA[i]!, oldNo: start + i + 1, newNo: null });
        i++;
      }
    }
  }
  for (let k = 0; k < a.length - endA; k++) {
    out.push({ op: 'same', text: a[endA + k]!, oldNo: endA + k + 1, newNo: endB + k + 1 });
  }
  return out;
}

export function diffStats(lines: DiffLine[]): { added: number; removed: number } {
  return {
    added: lines.filter(l => l.op === 'add').length,
    removed: lines.filter(l => l.op === 'del').length,
  };
}

/** Collapse long unchanged runs, keeping `context` lines around changes. */
export type DiffRow = DiffLine | { op: 'gap'; hidden: number };
export function withContext(lines: DiffLine[], context = 3): DiffRow[] {
  const keep = new Array<boolean>(lines.length).fill(false);
  lines.forEach((l, i) => {
    if (l.op === 'same') return;
    for (let k = Math.max(0, i - context); k <= Math.min(lines.length - 1, i + context); k++) {
      keep[k] = true;
    }
  });
  const rows: DiffRow[] = [];
  let hidden = 0;
  lines.forEach((l, i) => {
    if (keep[i]) {
      if (hidden) rows.push({ op: 'gap', hidden });
      hidden = 0;
      rows.push(l);
    } else hidden++;
  });
  if (hidden) rows.push({ op: 'gap', hidden });
  return rows;
}
