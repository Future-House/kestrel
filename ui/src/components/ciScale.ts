/** Linear map from effect units to SVG x, clamped to the domain. */
export const CI_WIDTH = 168;
const PAD = 6;

export function scale(domain: readonly [number, number], width = CI_WIDTH) {
  const [lo, hi] = domain;
  const inner = width - 2 * PAD;
  return (v: number) => PAD + ((Math.min(Math.max(v, lo), hi) - lo) / (hi - lo)) * inner;
}
