import { CircleAlert, CircleCheck, Info, TriangleAlert, X, type LucideIcon } from 'lucide-react';
import { Toast } from 'radix-ui';
import { useTranslation } from 'react-i18next';

import { cn } from './cn';
import { dismissToast, useToasts, type ToastTone } from './toast-store';
import { TONE_TEXT } from './tones';

const ICONS: Record<ToastTone, LucideIcon> = {
  info: Info,
  success: CircleCheck,
  warning: TriangleAlert,
  danger: CircleAlert,
};

/**
 * Renders the notification queue (toast-store.ts) on Radix Toast: announced to screen
 * readers (errors assertively), dismissible by button, swipe and Escape, paused while
 * hovered or focused, and reachable with F8. Mount it once, inside the app providers.
 */
export function Toaster() {
  const { t } = useTranslation();
  const items = useToasts();

  return (
    <Toast.Provider swipeDirection="right" label={t('toast.label')}>
      {items.map((item) => {
        const Icon = ICONS[item.tone];
        return (
          <Toast.Root
            key={item.id}
            duration={item.duration}
            type={item.tone === 'danger' ? 'foreground' : 'background'}
            onOpenChange={(open) => {
              if (!open) dismissToast(item.id);
            }}
            className={cn(
              'flex items-start gap-3 rounded-lg border border-border bg-surface p-4 text-fg shadow-overlay',
              'data-[state=open]:animate-[dm-fade-in_150ms_ease-out]',
              'data-[swipe=move]:translate-x-[var(--radix-toast-swipe-move-x)]',
              'data-[swipe=end]:animate-[dm-fade-out_100ms_ease-in]',
            )}
          >
            <Icon aria-hidden="true" className={cn('mt-0.5 size-5 shrink-0', TONE_TEXT[item.tone])} />
            <div className="flex min-w-0 flex-1 flex-col gap-0.5">
              <Toast.Title className="font-semibold">{item.title}</Toast.Title>
              {item.description ? (
                <Toast.Description className="text-[0.9375rem] text-fg-muted">{item.description}</Toast.Description>
              ) : null}
            </div>
            <Toast.Close className="-my-2.5 -mr-2.5 grid size-11 shrink-0 place-items-center rounded-md text-fg-muted hover:bg-surface-muted hover:text-fg">
              <X aria-hidden="true" className="size-4" />
              <span className="sr-only">{t('toast.close')}</span>
            </Toast.Close>
          </Toast.Root>
        );
      })}
      <Toast.Viewport label={t('toast.region', { hotkey: 'F8' })} className="fixed right-0 bottom-0 z-[60] m-0 flex w-full max-w-md list-none flex-col gap-2 p-4 outline-none sm:p-6" />
    </Toast.Provider>
  );
}
