import { ChevronLeft, ChevronRight } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { currentLanguage } from '../../lib/i18n';
import { formatCount } from '../../lib/format';
import { Button } from './Button';
import { cn } from './cn';

/** "Next" on phones, "Next page" from 640 px; screen readers always hear the full text. */
function PageLabel({ short, full }: { short: string; full: string }) {
  return (
    <>
      <span aria-hidden="true" className="sm:hidden">
        {short}
      </span>
      <span className="max-sm:sr-only">{full}</span>
    </>
  );
}

interface PaginationProps {
  /** 1-based page number. */
  page: number;
  pageSize: number;
  /** Rows on this page. */
  pageCount: number;
  /** Rows in the whole result (`totalCount`). */
  total: number;
  hasNext: boolean;
  onPrevious: () => void;
  onNext: () => void;
  /** A page is loading: the buttons show it. */
  loading?: boolean;
  className?: string;
}

/**
 * Previous/next paging for the contract's forward cursors (the view keeps the cursors of
 * the pages it visited to go back). Shows "26-50 of 120".
 */
export function Pagination({ page, pageSize, pageCount, total, hasNext, onPrevious, onNext, loading = false, className }: PaginationProps) {
  const { t } = useTranslation();
  const language = currentLanguage();
  const from = total === 0 ? 0 : (page - 1) * pageSize + 1;
  const to = (page - 1) * pageSize + pageCount;
  const previousUnavailable = page <= 1 || loading;
  const nextUnavailable = !hasNext || loading;

  return (
    <nav aria-label={t('pagination.label')} className={cn('flex flex-wrap items-center justify-between gap-3', className)}>
      <p className="text-sm text-fg-muted" aria-live="polite">
        {t('pagination.range', {
          from: formatCount(from, language),
          to: formatCount(to, language),
          total: formatCount(total, language),
        })}
      </p>
      <div className="flex items-center gap-2">
        {/* aria-disabled, not disabled: the button keeps the keyboard focus when it
            becomes unavailable (e.g. after moving to the last page). */}
        <Button
          icon={ChevronLeft}
          aria-disabled={previousUnavailable || undefined}
          onClick={() => {
            if (!previousUnavailable) onPrevious();
          }}
        >
          <PageLabel short={t('pagination.previousShort')} full={t('pagination.previous')} />
        </Button>
        <Button
          aria-disabled={nextUnavailable || undefined}
          onClick={() => {
            if (!nextUnavailable) onNext();
          }}
        >
          <PageLabel short={t('pagination.nextShort')} full={t('pagination.next')} />
          <ChevronRight aria-hidden="true" className="size-4 shrink-0" />
        </Button>
      </div>
    </nav>
  );
}
