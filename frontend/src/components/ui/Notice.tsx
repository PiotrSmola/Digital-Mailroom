import { CircleAlert, CircleCheck, Info, TriangleAlert, X, type LucideIcon } from 'lucide-react';
import type { ReactNode, Ref } from 'react';
import { useTranslation } from 'react-i18next';

import { cn } from './cn';
import { TONE_CLASSES, type Tone } from './tones';

type NoticeTone = Extract<Tone, 'info' | 'success' | 'warning' | 'danger' | 'neutral'>;

const ICONS: Record<NoticeTone, LucideIcon> = {
  info: Info,
  neutral: Info,
  success: CircleCheck,
  warning: TriangleAlert,
  danger: CircleAlert,
};

interface NoticeProps {
  tone?: NoticeTone;
  title?: ReactNode;
  children?: ReactNode;
  /**
   * `alert` announces at once (errors after an action), `status` politely (a change the
   * user did not ask for); none for notices present from the start.
   */
  role?: 'alert' | 'status';
  onDismiss?: () => void;
  className?: string;
  ref?: Ref<HTMLDivElement>;
  /** For moving focus to the notice (e.g. a form's error summary). */
  tabIndex?: number;
  id?: string;
}

/** An inline message box: an icon, an optional title and text, in a tone. */
export function Notice({ tone = 'info', title, children, role, onDismiss, className, ref, tabIndex, id }: NoticeProps) {
  const { t } = useTranslation();
  const Icon = ICONS[tone];
  return (
    <div
      ref={ref}
      id={id}
      role={role}
      tabIndex={tabIndex}
      className={cn('flex items-start gap-3 rounded-md border px-4 py-3', TONE_CLASSES[tone], className)}
    >
      <Icon aria-hidden="true" className="mt-0.5 size-5 shrink-0" />
      <div className="flex min-w-0 flex-1 flex-col gap-0.5 text-fg">
        {title ? <p className="font-semibold">{title}</p> : null}
        {children ? <div className="text-[0.9375rem]">{children}</div> : null}
      </div>
      {onDismiss ? (
        <button
          type="button"
          onClick={onDismiss}
          className="-my-2 -mr-2 grid size-10 shrink-0 place-items-center rounded-md text-fg-muted hover:bg-surface hover:text-fg"
        >
          <X aria-hidden="true" className="size-4" />
          <span className="sr-only">{t('actions.dismiss')}</span>
        </button>
      ) : null}
    </div>
  );
}
