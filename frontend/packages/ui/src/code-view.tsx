import * as React from 'react';
import { cva, type VariantProps } from 'class-variance-authority';

import { buttonVariants } from './button.tsx';
import { cn } from './utils.ts';

function CodeView({ className, ...props }: React.ComponentProps<'div'>) {
  return (
    <div
      data-slot="code-view"
      role="region"
      aria-label="Source"
      className={cn(
        'bg-secondary text-secondary-foreground overflow-hidden rounded-lg border font-mono text-xs',
        className
      )}
      {...props}
    />
  );
}

const codeLineVariants = cva('flex leading-[18px] whitespace-pre', {
  variants: {
    tone: {
      default: '',
      blue: 'bg-signal-blue/15',
      violet: 'bg-signal-violet/15',
    },
  },
  defaultVariants: { tone: 'default' },
});

export type CodeLineProps = React.ComponentProps<'div'> &
  VariantProps<typeof codeLineVariants>;

function CodeLine({ className, tone, ...props }: CodeLineProps) {
  return (
    <div
      data-slot="code-line"
      data-tone={tone ?? 'default'}
      className={cn(codeLineVariants({ tone }), className)}
      {...props}
    />
  );
}

function CodeLineNumber({ className, ...props }: React.ComponentProps<'span'>) {
  return (
    <span
      data-slot="code-line-number"
      className={cn(
        'text-muted-foreground w-13 shrink-0 pr-3 text-right select-none',
        className
      )}
      {...props}
    />
  );
}

export type CodeLineTextProps = React.ComponentProps<'span'> & {
  /** Draws the whole line as a comment. */
  comment?: boolean;
};

function CodeLineText({
  className,
  comment = false,
  ...props
}: CodeLineTextProps) {
  return (
    <span
      data-slot="code-line-text"
      className={cn(
        'min-w-0 flex-1 overflow-hidden text-ellipsis select-text',
        comment && 'text-muted-foreground italic',
        className
      )}
      {...props}
    />
  );
}

/** Stands in for hidden lines and shows them when clicked. */
function CodeFold({ className, ...props }: React.ComponentProps<'button'>) {
  return (
    <button
      type="button"
      data-slot="code-fold"
      className={cn(
        buttonVariants({ variant: 'link' }),
        'text-muted-foreground inline h-auto p-0 text-xs font-normal italic underline decoration-dotted',
        className
      )}
      {...props}
    />
  );
}

export {
  CodeView,
  CodeLine,
  CodeLineNumber,
  CodeLineText,
  CodeFold,
  codeLineVariants,
};
