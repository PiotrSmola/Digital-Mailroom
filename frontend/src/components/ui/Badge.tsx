import type { LucideIcon } from 'lucide-react';
import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';

import type { DocumentStatus, FieldState } from '../../api/enums';
import { enumLabel } from '../../lib/codes';
import { cn } from './cn';
import { FIELD_STATE_STYLE, STATUS_STYLE, TONE_CLASSES, TONE_TEXT, type Tone } from './tones';

interface BadgeProps {
  tone?: Tone;
  icon?: LucideIcon;
  children: ReactNode;
  className?: string;
}

/** A small label with a tone. Give it an icon when the tone carries meaning. */
export function Badge({ tone = 'neutral', icon: Icon, children, className }: BadgeProps) {
  return (
    <span
      className={cn(
        'inline-flex max-w-full items-center gap-1.5 rounded-md border px-2 py-0.5 align-middle',
        'text-[0.8125rem] leading-5 font-medium whitespace-nowrap',
        TONE_CLASSES[tone],
        className,
      )}
    >
      {Icon ? <Icon aria-hidden="true" className="size-3.5 shrink-0" /> : null}
      <span className="truncate">{children}</span>
    </span>
  );
}

/** A document status: its icon, its tone and its translated name. */
export function StatusBadge({ status, className }: { status: DocumentStatus; className?: string }) {
  useTranslation('contract');
  const { tone, icon } = STATUS_STYLE[status];
  return (
    <Badge tone={tone} icon={icon} className={className}>
      {enumLabel('DocumentStatus', status)}
    </Badge>
  );
}

interface FieldStateBadgeProps {
  state: FieldState;
  /**
   * `compact`: only the icon, for dense forms; the state is still announced (screen
   * reader text) and shown as a tooltip.
   */
  compact?: boolean;
  className?: string;
}

/** The state of one extracted field (confirmed, uncertain, failed a rule, assessment). */
export function FieldStateBadge({ state, compact = false, className }: FieldStateBadgeProps) {
  const { t } = useTranslation('contract');
  const { tone, icon: Icon } = FIELD_STATE_STYLE[state];
  const label = enumLabel('FieldState', state);
  if (compact) {
    return (
      <span className={cn('inline-flex size-6 items-center justify-center', TONE_TEXT[tone], className)} title={t(`fieldStateHint.${state}`)}>
        <Icon aria-hidden="true" className="size-4" />
        <span className="sr-only">{label}</span>
      </span>
    );
  }
  return (
    <Badge tone={tone} icon={Icon} className={className}>
      {label}
    </Badge>
  );
}
