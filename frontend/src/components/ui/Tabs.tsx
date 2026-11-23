// Tabs on Radix (roving focus with arrow keys, aria-selected, tab panels).
import { Tabs as RadixTabs } from 'radix-ui';
import type { ComponentPropsWithRef } from 'react';

import { cn } from './cn';

export const Tabs = RadixTabs.Root;

export function TabList({ className, ...props }: ComponentPropsWithRef<typeof RadixTabs.List>) {
  return <RadixTabs.List className={cn('flex gap-1 overflow-x-auto border-b border-border', className)} {...props} />;
}

export function Tab({ className, ...props }: ComponentPropsWithRef<typeof RadixTabs.Trigger>) {
  return (
    <RadixTabs.Trigger
      className={cn(
        // The selected tab: accent text, a 2 px accent underline and bold weight, so the
        // selection is not told by colour alone.
        '-mb-px inline-flex min-h-11 items-center gap-2 border-b-2 border-transparent px-3 text-[0.9375rem] font-medium whitespace-nowrap',
        'text-fg-muted hover:text-fg',
        'data-[state=active]:border-accent data-[state=active]:font-semibold data-[state=active]:text-accent',
        'forced-colors:data-[state=active]:border-[Highlight]',
        className,
      )}
      {...props}
    />
  );
}

export function TabPanel({ className, ...props }: ComponentPropsWithRef<typeof RadixTabs.Content>) {
  return <RadixTabs.Content className={cn('pt-5', className)} {...props} />;
}
