import { Mail } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { ORGANIZATION_NAME } from '../config/organization';
import { cn } from './ui/cn';

/**
 * The mark, the application name and the organisation (header and sign-in screen).
 * `compact`: the organisation is left out below 640 px, where the header has no room.
 */
export function BrandMark({ className, compact = false }: { className?: string; compact?: boolean }) {
  const { t } = useTranslation();
  return (
    <span className={cn('flex min-w-0 items-center gap-3', className)}>
      <span className="grid size-9 shrink-0 place-items-center rounded-md bg-accent text-on-accent">
        <Mail aria-hidden="true" className="size-5" />
      </span>
      <span className="flex min-w-0 flex-col leading-tight">
        <span className="font-semibold text-fg">{t('app.name')}</span>
        {/* Wraps instead of truncating: narrow screens and enlarged text keep it all. */}
        <span className={cn('text-sm break-words text-fg-muted', compact && 'max-sm:hidden')}>{ORGANIZATION_NAME}</span>
      </span>
    </span>
  );
}
