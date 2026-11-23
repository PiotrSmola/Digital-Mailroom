import { ChartColumn, Inbox, TriangleAlert, type LucideIcon } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { NavLink } from 'react-router';

import { currentLanguage } from '../../lib/i18n';
import { formatCount } from '../../lib/format';
import { cn } from '../ui/cn';
import { TONE_CLASSES } from '../ui/tones';
import { useNavCounts } from './useNavCounts';

interface MainNavProps {
  /** Called after a link is followed (the mobile menu closes itself). */
  onNavigate?: () => void;
  className?: string;
}

interface NavItem {
  to: string;
  label: string;
  icon: LucideIcon;
  /** `end`: active only on exactly this path (the inbox at `/`). */
  end?: boolean;
  count?: { value: number; text: string; tone: 'warning' | 'danger' };
}

/**
 * The main navigation: Inbox (with the number of documents waiting for review), Errors
 * (with the number of failed documents) and Statistics. The current page is marked with
 * `aria-current`, a bar, bold text and the accent colour.
 */
export function MainNav({ onNavigate, className }: MainNavProps) {
  const { t } = useTranslation();
  const counts = useNavCounts().data;
  const language = currentLanguage();
  const toReview = counts?.NEEDS_REVIEW ?? 0;
  const failed = counts?.FAILED ?? 0;

  const items: NavItem[] = [
    {
      to: '/',
      end: true,
      label: t('nav.inbox'),
      icon: Inbox,
      count: toReview ? { value: toReview, text: t('nav.toReview', { count: toReview }), tone: 'warning' } : undefined,
    },
    {
      to: '/failed',
      label: t('nav.failed'),
      icon: TriangleAlert,
      count: failed ? { value: failed, text: t('nav.failedCount', { count: failed }), tone: 'danger' } : undefined,
    },
    { to: '/stats', label: t('nav.stats'), icon: ChartColumn },
  ];

  return (
    <nav aria-label={t('nav.label')} className={className}>
      <ul className="flex flex-col gap-1">
        {items.map(({ to, end, label, icon: Icon, count }) => (
          <li key={to}>
            <NavLink
              to={to}
              end={end}
              onClick={onNavigate}
              className={({ isActive }) =>
                cn(
                  'relative flex min-h-11 items-center gap-3 rounded-md px-3 no-underline',
                  isActive
                    ? 'bg-accent-subtle font-semibold text-accent before:absolute before:inset-y-2 before:left-0 before:w-[3px] before:rounded-full before:bg-accent hover:text-accent forced-colors:before:bg-[Highlight]'
                    : 'font-medium text-fg-muted hover:bg-surface-muted hover:text-fg',
                )
              }
            >
              <Icon aria-hidden="true" className="size-5 shrink-0" />
              <span className="flex-1">{label}</span>
              {/* A space between the name and the count in the accessible name, whatever
                  the browser does with the flex layout ("Inbox (3 to review)"). */}
              {count ? ' ' : null}
              {count ? (
                <span
                  className={cn(
                    'min-w-7 rounded-md border px-1.5 text-center text-[0.8125rem] leading-5 font-semibold tabular-nums',
                    TONE_CLASSES[count.tone],
                  )}
                >
                  <span aria-hidden="true">{formatCount(count.value, language)}</span>
                  <span className="sr-only">{`(${count.text})`}</span>
                </span>
              ) : null}
            </NavLink>
          </li>
        ))}
      </ul>
    </nav>
  );
}
