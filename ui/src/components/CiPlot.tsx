/**
 * Minimal forest-plot glyph for one effect and its 95% CI (hand-rolled SVG, no chart library).
 * All rows of a table share one symmetric domain so intervals are comparable by eye.
 * The table next to it remains the source of truth; the SVG carries a text alternative.
 */
import { fmtCi, fmtEffect } from '@/data';
import { CI_WIDTH, scale } from './ciScale';

interface CiPlotProps {
  effect: number | null;
  ci: readonly [number, number] | null;
  threshold: number;
  domain: readonly [number, number];
}

export function CiPlot({ effect, ci, threshold, domain }: CiPlotProps) {
  const x = scale(domain);
  const h = 22;
  const mid = h / 2;
  const label =
    effect === null || ci === null
      ? 'no effect estimate'
      : `effect ${fmtEffect(effect)}, 95% CI ${fmtCi(ci)}, threshold ±${threshold}`;
  return (
    <svg
      width={CI_WIDTH}
      height={h}
      viewBox={`0 0 ${CI_WIDTH} ${h}`}
      role="img"
      aria-label={label}
      className="block overflow-visible text-foreground"
    >
      <rect
        x={x(-threshold)}
        y={2}
        width={Math.max(0, x(threshold) - x(-threshold))}
        height={h - 4}
        className="fill-muted"
      />
      <line x1={x(0)} x2={x(0)} y1={0} y2={h} className="stroke-muted-foreground" strokeWidth={1} />
      {[-threshold, threshold].map(t => (
        <line
          key={t}
          x1={x(t)}
          x2={x(t)}
          y1={2}
          y2={h - 2}
          className="stroke-muted-foreground"
          strokeDasharray="2 2"
          strokeWidth={1}
        />
      ))}
      {ci !== null && (
        <>
          <line
            x1={x(ci[0])}
            x2={x(ci[1])}
            y1={mid}
            y2={mid}
            stroke="currentColor"
            strokeWidth={2}
          />
          {[ci[0], ci[1]].map((v, i) => (
            <line
              key={i}
              x1={x(v)}
              x2={x(v)}
              y1={mid - 4}
              y2={mid + 4}
              stroke="currentColor"
              strokeWidth={1.5}
            />
          ))}
        </>
      )}
      {effect !== null && (
        <rect
          x={x(effect) - 3.5}
          y={mid - 3.5}
          width={7}
          height={7}
          transform={`rotate(45 ${x(effect)} ${mid})`}
          fill="currentColor"
        />
      )}
      {effect === null && (
        <text
          x={CI_WIDTH / 2}
          y={mid + 4}
          textAnchor="middle"
          className="fill-muted-foreground text-[10px]"
        >
          no data
        </text>
      )}
    </svg>
  );
}

/** Axis labels for the CI column header (same scale as the rows). */
export function CiAxis({ domain }: { domain: readonly [number, number] }) {
  const x = scale(domain);
  const ticks = [domain[0], 0, domain[1]];
  return (
    <svg width={CI_WIDTH} height={14} aria-hidden className="block">
      {ticks.map(t => (
        <text
          key={t}
          x={x(t)}
          y={11}
          textAnchor={t === domain[0] ? 'start' : t === domain[1] ? 'end' : 'middle'}
          className="fill-muted-foreground font-mono text-[10px]"
        >
          {t === 0 ? '0' : fmtEffect(t)}
        </text>
      ))}
    </svg>
  );
}
