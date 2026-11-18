// Kestrel-authored replacement for @carbon/icons-react's <Icon> wrapper (no runtime
// dependency on Carbon, no telemetry). Geometry is generated into ./icons.ts.
import * as React from 'react';

export type IconNode = [tag: string, attrs: Record<string, string>];

export interface IconProps extends React.SVGProps<SVGSVGElement> {
  size?: number | string;
  title?: string;
}

export function createIcon(
  name: string,
  viewBox: string,
  nodes: IconNode[]
): React.ForwardRefExoticComponent<
  IconProps & React.RefAttributes<SVGSVGElement>
> {
  const Icon = React.forwardRef<SVGSVGElement, IconProps>(function Icon(
    { size = 16, title, children, ...rest },
    ref
  ) {
    const labelled =
      title !== undefined ||
      rest['aria-label'] !== undefined ||
      rest['aria-labelledby'] !== undefined;
    return (
      <svg
        ref={ref}
        xmlns="http://www.w3.org/2000/svg"
        viewBox={viewBox}
        width={size}
        height={size}
        fill="currentColor"
        focusable="false"
        preserveAspectRatio="xMidYMid meet"
        aria-hidden={labelled ? undefined : true}
        role={labelled ? 'img' : undefined}
        {...rest}
      >
        {title !== undefined && <title>{title}</title>}
        {nodes.map(([tag, attrs], i) => React.createElement(tag, { key: i, ...attrs }))}
        {children}
      </svg>
    );
  });
  Icon.displayName = name;
  return Icon;
}
