// Modal dialogs on Radix: focus moves in and is trapped, Escape and the close button
// close, focus returns to the trigger, the page behind is inert.
import { X } from 'lucide-react';
import { Dialog as RadixDialog } from 'radix-ui';
import type { ComponentPropsWithRef, ReactNode } from 'react';
import { useTranslation } from 'react-i18next';

import { cn } from './cn';

export const Dialog = RadixDialog.Root;
export const DialogTrigger = RadixDialog.Trigger;
export const DialogClose = RadixDialog.Close;

interface DialogContentProps extends Omit<ComponentPropsWithRef<typeof RadixDialog.Content>, 'title'> {
  title: ReactNode;
  /** One or two sentences under the title; read when the dialog opens. */
  description?: ReactNode;
  /** `center`: a dialog; `sheet`: a panel sliding from the left edge (mobile navigation). */
  variant?: 'center' | 'sheet';
  /** Hide the title visually (it still names the dialog). */
  hideTitle?: boolean;
  children?: ReactNode;
}

export function DialogContent({
  title,
  description,
  variant = 'center',
  hideTitle = false,
  className,
  children,
  ...props
}: DialogContentProps) {
  const { t } = useTranslation();
  return (
    <RadixDialog.Portal>
      <RadixDialog.Overlay className="fixed inset-0 z-40 bg-backdrop data-[state=open]:animate-[dm-fade-in_150ms_ease-out]" />
      <RadixDialog.Content
        // Without a description Radix warns unless aria-describedby is explicitly unset.
        {...(description ? {} : { 'aria-describedby': undefined })}
        className={cn(
          'fixed z-50 flex flex-col border-border bg-surface text-fg shadow-overlay focus:outline-none',
          variant === 'center'
            ? 'top-1/2 left-1/2 max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-lg -translate-x-1/2 -translate-y-1/2 overflow-y-auto rounded-lg border p-6 data-[state=open]:animate-[dm-fade-in_150ms_ease-out]'
            : 'inset-y-0 left-0 w-[min(20rem,calc(100%-3rem))] overflow-y-auto border-r p-4 data-[state=open]:animate-[dm-slide-in-left_180ms_ease-out]',
          className,
        )}
        {...props}
      >
        <div className="flex items-start justify-between gap-4">
          <div className={cn('flex flex-col gap-1', hideTitle && 'sr-only')}>
            <RadixDialog.Title className="text-lg font-semibold">{title}</RadixDialog.Title>
            {description ? (
              <RadixDialog.Description className="text-fg-muted">{description}</RadixDialog.Description>
            ) : null}
          </div>
          <RadixDialog.Close className="-mt-2 -mr-2 ml-auto grid size-11 shrink-0 place-items-center rounded-md text-fg-muted hover:bg-surface-muted hover:text-fg">
            <X aria-hidden="true" className="size-5" />
            <span className="sr-only">{t('actions.close')}</span>
          </RadixDialog.Close>
        </div>
        {children}
      </RadixDialog.Content>
    </RadixDialog.Portal>
  );
}

/** The row of buttons at the bottom of a dialog: primary action last (rightmost). */
export function DialogActions({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cn('mt-6 flex flex-wrap justify-end gap-3', className)}>{children}</div>;
}
