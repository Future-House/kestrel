import * as React from 'react';
import { Slot } from '@radix-ui/react-slot';
import { cva, type VariantProps } from 'class-variance-authority';

import { cn } from './utils.ts';

const graphNodeVariants = cva(
  'flex flex-col justify-center overflow-hidden rounded-lg border px-2.5 text-left text-sm outline-none transition-[opacity,border-color,box-shadow] focus-visible:border-ring focus-visible:ring-ring/50 focus-visible:ring-[3px] [button&]:hover:border-signal-blue [button&]:hover:opacity-100',
  {
    variants: {
      variant: {
        default:
          'bg-secondary text-secondary-foreground border-regular-contrast-border',
        muted: 'bg-card text-card-foreground border-regular-contrast-border',
        unknown: 'bg-signal-violet/10 text-foreground border-signal-violet',
      },
      selected: {
        true: 'border-signal-brand ring-signal-brand ring-1',
        false: '',
      },
      dimmed: { true: 'opacity-45', false: '' },
      dashed: { true: 'border-dashed', false: '' },
    },
    compoundVariants: [
      {
        variant: ['default', 'muted'],
        selected: false,
        dashed: true,
        className: 'border-muted-foreground',
      },
    ],
    defaultVariants: {
      variant: 'default',
      selected: false,
      dimmed: false,
      dashed: false,
    },
  }
);

export type GraphNodeProps = React.ComponentProps<'div'> &
  VariantProps<typeof graphNodeVariants> & {
    /** Renders the child element, such as a button, in place of a div. */
    asChild?: boolean;
  };

function GraphNode({
  className,
  variant,
  selected,
  dimmed,
  dashed,
  asChild = false,
  ...props
}: GraphNodeProps) {
  const Comp = asChild ? Slot : 'div';

  return (
    <Comp
      data-slot="graph-node"
      data-variant={variant ?? 'default'}
      data-selected={selected ? true : undefined}
      className={cn(
        graphNodeVariants({ variant, selected, dimmed, dashed }),
        className
      )}
      {...props}
    />
  );
}

function GraphNodeTitle({ className, ...props }: React.ComponentProps<'span'>) {
  return (
    <span
      data-slot="graph-node-title"
      className={cn('truncate font-semibold', className)}
      {...props}
    />
  );
}

function GraphNodeDescription({
  className,
  ...props
}: React.ComponentProps<'span'>) {
  return (
    <span
      data-slot="graph-node-description"
      className={cn('text-muted-foreground truncate text-xs', className)}
      {...props}
    />
  );
}

function GraphGroup({ className, ...props }: React.ComponentProps<'div'>) {
  return (
    <div
      data-slot="graph-group"
      className={cn(
        'text-foreground rounded-xl border px-3.5 py-2.5 text-sm font-semibold',
        className
      )}
      {...props}
    />
  );
}

const graphEdgeVariants = cva('fill-none', {
  variants: {
    tone: {
      neutral: 'stroke-muted-foreground',
      blue: 'stroke-signal-blue',
      green: 'stroke-signal-green',
      violet: 'stroke-signal-violet',
    },
    dotted: {
      true: '[stroke-dasharray:0.5_6] [stroke-linecap:round] [stroke-width:2.5]',
      false: '[stroke-width:1.6]',
    },
  },
  defaultVariants: { tone: 'neutral', dotted: false },
});

export type GraphEdgeTone = NonNullable<
  VariantProps<typeof graphEdgeVariants>['tone']
>;

/** The CSS color of each tone, for arrowheads that a graph library draws. */
const graphEdgeColors: Record<GraphEdgeTone, string> = {
  neutral: 'var(--muted-foreground)',
  blue: 'var(--signal-blue)',
  green: 'var(--signal-green)',
  violet: 'var(--signal-violet)',
};

export type GraphEdgeProps = React.ComponentProps<'path'> &
  VariantProps<typeof graphEdgeVariants>;

/** One line of a graph. Render it inside an svg. */
function GraphEdge({ className, tone, dotted, ...props }: GraphEdgeProps) {
  return (
    <path
      data-slot="graph-edge"
      data-tone={tone ?? 'neutral'}
      className={cn(graphEdgeVariants({ tone, dotted }), className)}
      {...props}
    />
  );
}

export {
  GraphNode,
  GraphNodeTitle,
  GraphNodeDescription,
  GraphGroup,
  GraphEdge,
  graphNodeVariants,
  graphEdgeVariants,
  graphEdgeColors,
};
