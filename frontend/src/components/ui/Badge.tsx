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
  /**
   * `true`: long labels wrap onto further lines instead of being cut with an ellipsis
   * (long translated codes, e.g. an error code in a narrow column). Default: one line.
   */
  wrap?: boolean;
  children: ReactNode;
  className?: string;
}

/** A small label with a tone. Give it an icon when the tone carries meaning. */
export function Badge({ tone = 'neutral', icon: Icon, wrap = false, children, className }: BadgeProps) {
  return (
    <span
      className={cn(
        'inline-flex max-w-full gap-1.5 rounded-md border px-2 py-0.5 align-middle',
        'text-[0.8125rem] leading-5 font-medium',
        wrap ? 'items-start whitespace-normal' : 'items-center whitespace-nowrap',
        TONE_CLASSES[tone],
        className,
      )}
    >
      {Icon ? <Icon aria-hidden="true" className={cn('size-3.5 shrink-0', wrap && 'mt-[0.1875rem]')} /> : null}
      <span className={wrap ? 'min-w-0 break-words' : 'truncate'}>{children}</span>
    </span>
  );
}

/** A document status: its icon, its tone and its translated name. */
export function StatusBadge({ status, wrap, className }: { status: DocumentStatus; wrap?: boolean; className?: string }) {
  useTranslation('contract');
  const { tone, icon } = STATUS_STYLE[status];
  return (
    <Badge tone={tone} icon={icon} wrap={wrap} className={className}>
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
