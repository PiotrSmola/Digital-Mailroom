import type { ReactNode } from 'react';

import { cn } from '../../components/ui/cn';

interface SectionHeadingProps {
  id: string;
  level: 2 | 3;
  children: ReactNode;
  className?: string;
}

/** Section headings of the details view: h2 for the areas, h3 for the parts of the data. */
export function SectionHeading({ id, level, children, className }: SectionHeadingProps) {
  const Heading = level === 2 ? 'h2' : 'h3';
  return (
    <Heading id={id} className={cn(level === 2 ? 'text-lg font-semibold text-fg' : 'text-base font-semibold text-fg', className)}>
      {children}
    </Heading>
  );
}
