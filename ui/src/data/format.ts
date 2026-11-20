/** Number formatting. Callers must only pass real numbers: n/a and missing are not numbers. */

const MINUS = '\u2212';

/** 3 significant digits, trailing zeros trimmed (matches report.md's `:.3g`). */
export function fmtValue(v: number): string {
  if (!Number.isFinite(v)) return String(v);
  if (v === 0) return '0';
  const s = Number(v.toPrecision(3)).toString();
  return s.replace('-', MINUS);
}

/** Compact two-significant-digit readings for the run explorer. */
export function fmtTraceValue(v: number): string {
  if (!Number.isFinite(v)) return String(v);
  const rounded = Number(v.toPrecision(2));
  const magnitude = Math.abs(rounded);
  if (magnitude >= 10_000 || (magnitude > 0 && magnitude < 0.01)) {
    return rounded.toExponential().replace('e+', 'e').replace('-', MINUS);
  }
  return String(rounded).replace('-', MINUS);
}

/** Signed, fixed 2 decimals: effects and CI bounds. */
export function fmtEffect(v: number): string {
  const s = Math.abs(v).toFixed(2);
  if (s === '0.00') return '0.00';
  return (v < 0 ? MINUS : '+') + s;
}

export function fmtMean(v: number): string {
  return v.toFixed(2);
}

export function fmtP(v: number): string {
  if (v < 0.001) return '<0.001';
  return Number(v.toPrecision(2)).toString();
}

export function fmtCi(ci: readonly [number, number]): string {
  return `[${fmtEffect(ci[0])}, ${fmtEffect(ci[1])}]`;
}

export function fmtDate(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toISOString().replace('T', ' ').slice(0, 16) + ' UTC';
}

export function shortHash(h: string, n = 12): string {
  const [algo, rest] = h.includes(':') ? h.split(':', 2) : ['', h];
  return (algo ? `${algo}:` : '') + (rest ?? '').slice(0, n) + ((rest ?? '').length > n ? '…' : '');
}
