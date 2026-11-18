import { cn } from '@feathers/lib/utils';
import {
  DESIGN_STATUS_LABEL,
  OUTCOME_LABEL,
  OUTCOME_TONE,
  PROVENANCE_LABEL,
  SPLIT_LABEL,
  type DesignStatus,
  type Provenance,
  type Split,
  type VariantOutcome,
} from '@/data';
import { StatusChip, type ChipTone } from './StatusChip';

/** Dev vs held-out, always spelled out. Held-out uses a heavier outline so it stands apart. */
export function SplitBadge({ split, what }: { split: Split; what?: 'case' | 'variant' | 'task' }) {
  return (
    <span
      data-split={split}
      className={cn(
        'inline-flex w-fit items-center rounded-md border px-1.5 py-0.5 text-xs font-medium whitespace-nowrap text-foreground',
        split === 'heldout' ? 'border-2 border-foreground font-semibold' : 'border-border'
      )}
    >
      {what ? <span className="sr-only">{what} split: </span> : null}
      {SPLIT_LABEL[split]}
    </span>
  );
}

export function OutcomeBadge({ outcome }: { outcome: VariantOutcome }) {
  return (
    <StatusChip
      tone={OUTCOME_TONE[outcome]}
      label={OUTCOME_LABEL[outcome]}
      data-outcome={outcome}
    />
  );
}

const DESIGN_TONE: Record<DesignStatus, ChipTone> = {
  supported: 'good',
  unsupported: 'neutral',
  failed: 'bad',
  import_only: 'info',
};

export function DesignStatusBadge({ status, n }: { status: DesignStatus; n?: number }) {
  return (
    <StatusChip
      tone={DESIGN_TONE[status]}
      label={n === undefined ? DESIGN_STATUS_LABEL[status] : `${DESIGN_STATUS_LABEL[status]} ${n}`}
    />
  );
}

export function ProvenanceBadge({ provenance }: { provenance: Provenance | null }) {
  if (provenance === null) return <StatusChip tone="warn" label="provenance not recorded" />;
  const tone: ChipTone =
    provenance === 'synthetic_fixture' || provenance === 'generated' ? 'warn' : 'info';
  return <StatusChip tone={tone} label={PROVENANCE_LABEL[provenance]} />;
}
