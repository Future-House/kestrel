import * as React from 'react';
import {
  CheckmarkFilled,
  CircleDash,
  ErrorFilled,
  Information,
  WarningAltFilled,
} from '@feathers/icons';
import { cn } from '@feathers/lib/utils';
import type { Tone } from '@/data';

export type ChipTone = Tone | 'info';

const ICON: Record<ChipTone, React.ComponentType<{ className?: string }>> = {
  good: CheckmarkFilled,
  bad: ErrorFilled,
  warn: WarningAltFilled,
  info: Information,
  neutral: CircleDash,
};

const ICON_CLASS: Record<ChipTone, string> = {
  good: 'text-k-good',
  bad: 'text-k-bad',
  warn: 'text-k-warn',
  info: 'text-k-info',
  neutral: 'text-muted-foreground',
};

const BORDER: Record<ChipTone, string> = {
  good: 'border-k-good/50',
  bad: 'border-k-bad/60',
  warn: 'border-k-warn/60',
  info: 'border-k-info/50',
  neutral: 'border-dashed border-muted-foreground/60',
};

export interface StatusChipProps extends React.ComponentProps<'span'> {
  tone: ChipTone;
  /** Visible text. Status is never conveyed by colour alone. */
  label: string;
  /** Extra text for screen readers (e.g. the reason for n/a). */
  srDetail?: string;
}

/** Status pill: icon + text, foreground-coloured text for contrast; tone only tints border/icon. */
export function StatusChip({ tone, label, srDetail, className, ...rest }: StatusChipProps) {
  const Icon = ICON[tone];
  return (
    <span
      data-tone={tone}
      className={cn(
        'inline-flex w-fit shrink-0 items-center gap-1 rounded-md border bg-card px-1.5 py-0.5 text-xs font-medium whitespace-nowrap text-foreground',
        BORDER[tone],
        className
      )}
      {...rest}
    >
      <Icon className={cn('size-3 shrink-0', ICON_CLASS[tone])} aria-hidden />
      {label}
      {srDetail ? <span className="sr-only">: {srDetail}</span> : null}
    </span>
  );
}
