import { Tooltip, TooltipContent, TooltipTrigger } from '@feathers/components/tooltip';
import {
  fmtValue,
  METRIC_STATUS_HELP,
  METRIC_STATUS_LABEL,
  type MetricResult,
  type MetricStatus,
  type SummaryCell,
} from '@/data';
import { StatusChip, type ChipTone } from './StatusChip';

const STATUS_TONE: Record<Exclude<MetricStatus, 'computed'>, ChipTone> = {
  not_applicable: 'neutral',
  missing_label: 'info',
  error: 'bad',
};

function WithTip({ tip, children }: { tip: string; children: React.ReactElement }) {
  if (!tip) return children;
  return (
    <Tooltip>
      <TooltipTrigger asChild>{children}</TooltipTrigger>
      <TooltipContent className="max-w-sm">{tip}</TooltipContent>
    </Tooltip>
  );
}

/**
 * One metric result for one case × designer. Only `computed` results show a number;
 * n/a, awaiting-label, error, and absent records are visually distinct and never 0.
 */
export function MetricValue({ result }: { result: MetricResult | undefined }) {
  if (!result) {
    return (
      <span className="text-muted-foreground" title="No record for this metric">
        <span aria-hidden>·</span>
        <span className="sr-only">no record</span>
      </span>
    );
  }
  if (result.status === 'computed') {
    if (result.value === null) {
      return <StatusChip tone="warn" label="no value" srDetail="computed but no value recorded" />;
    }
    return (
      <WithTip tip={result.detail}>
        <span className="font-mono text-sm tabular-nums" data-status="computed">
          {fmtValue(result.value)}
        </span>
      </WithTip>
    );
  }
  const help = result.detail || METRIC_STATUS_HELP[result.status];
  return (
    <WithTip tip={help}>
      <StatusChip
        tone={STATUS_TONE[result.status]}
        label={METRIC_STATUS_LABEL[result.status]}
        srDetail={help}
        data-status={result.status}
        tabIndex={result.status === 'error' ? 0 : undefined}
      />
    </WithTip>
  );
}

const OTHER_LABEL: Record<keyof SummaryCell['other'], string> = {
  ...METRIC_STATUS_LABEL,
  computed: 'no value',
  absent: 'no record',
};
const OTHER_TONE: Record<keyof SummaryCell['other'], ChipTone> = {
  computed: 'warn',
  ...STATUS_TONE,
  absent: 'neutral',
};

/** Mean over computed cases, always with n; the remaining cases are listed by status. */
export function SummaryValue({ cell }: { cell: SummaryCell }) {
  const others = Object.entries(cell.other) as [keyof SummaryCell['other'], number][];
  return (
    <div className="flex flex-col items-start gap-1">
      {cell.mean !== null ? (
        <span className="font-mono text-sm tabular-nums" data-status="computed">
          {fmtValue(cell.mean)}{' '}
          <span className="text-xs text-muted-foreground">
            n={cell.computed}/{cell.total}
          </span>
        </span>
      ) : null}
      {others.length > 0 && (cell.mean === null || others.some(([k]) => k !== 'not_applicable')) ? (
        <span className="flex flex-wrap gap-1">
          {others.map(([status, n]) => (
            <StatusChip
              key={status}
              tone={OTHER_TONE[status]}
              label={`${OTHER_LABEL[status]} ×${n}`}
              data-status={status}
            />
          ))}
        </span>
      ) : null}
    </div>
  );
}
