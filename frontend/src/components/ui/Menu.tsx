// Drop-down menus on Radix (arrow keys, typeahead, Escape, focus return).
import { DropdownMenu } from 'radix-ui';
import type { ComponentPropsWithRef } from 'react';

import { cn } from './cn';

/**
 * A drop-down menu, not modal: a modal one hides the rest of the page from assistive
 * technology (`aria-hidden` on #root) while focus can still reach it, which axe reports as
 * `aria-hidden-focus`. Arrow keys, typeahead, Escape and focus return work the same.
 */
export function Menu({ modal = false, ...props }: ComponentPropsWithRef<typeof DropdownMenu.Root>) {
  return <DropdownMenu.Root modal={modal} {...props} />;
}
export const MenuTrigger = DropdownMenu.Trigger;

export function MenuContent({ className, sideOffset = 6, align = 'end', ...props }: ComponentPropsWithRef<typeof DropdownMenu.Content>) {
  return (
    <DropdownMenu.Portal>
      <DropdownMenu.Content
        sideOffset={sideOffset}
        align={align}
        collisionPadding={8}
        className={cn(
          'z-50 min-w-56 rounded-lg border border-border bg-surface p-1.5 text-fg shadow-overlay',
          'data-[state=open]:animate-[dm-fade-in_120ms_ease-out]',
          className,
        )}
        {...props}
      />
    </DropdownMenu.Portal>
  );
}

export function MenuItem({ className, ...props }: ComponentPropsWithRef<typeof DropdownMenu.Item>) {
  return (
    <DropdownMenu.Item
      className={cn(
        'flex min-h-11 cursor-pointer items-center gap-3 rounded-md px-3 text-[0.9375rem] outline-none select-none',
        'data-[highlighted]:bg-surface-muted data-[highlighted]:text-fg',
        'data-[disabled]:cursor-not-allowed data-[disabled]:opacity-60',
        // Forced colours: keep the highlighted item visible.
        'forced-colors:data-[highlighted]:outline-2 forced-colors:data-[highlighted]:outline-[Highlight]',
        className,
      )}
      {...props}
    />
  );
}

export function MenuLabel({ className, ...props }: ComponentPropsWithRef<typeof DropdownMenu.Label>) {
  return <DropdownMenu.Label className={cn('px-3 py-2', className)} {...props} />;
}

export function MenuSeparator({ className, ...props }: ComponentPropsWithRef<typeof DropdownMenu.Separator>) {
  return <DropdownMenu.Separator className={cn('my-1.5 h-px bg-border', className)} {...props} />;
}
