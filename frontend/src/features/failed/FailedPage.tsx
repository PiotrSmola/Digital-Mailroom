import { CircleCheck } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';

import { isApiError } from '../../api/errors';
import { Page } from '../../components/Page';
import { cn } from '../../components/ui/cn';
import { Pagination } from '../../components/ui/Pagination';
import { EmptyState, ErrorState, LoadingState, Skeleton } from '../../components/ui/States';
import { buttonClasses } from '../../components/ui/styles';
import { FailedList } from './FailedList';
import { FAILED_PAGE_SIZE, useFailedDocuments } from './useFailedDocuments';
import { useRetry } from './useRetry';

const LIST_HEADING_ID = 'failed-list-heading';

/**
 * Errors, route `/failed`: FAILED documents the user may see, most recent failure first,
 * with the failed stage, the reason (and the technical message for admins) and "Retry".
 *
 * Reads `failedDocuments(page)` under `queryKeys.failed.list(variables)`; live events
 * refetch it, and a document leaves the list as soon as it is no longer FAILED. The
 * contract has no bulk retry, so there is none here: each row retries with its own
 * `version`. Rejecting needs a reason and happens in the document's detail view.
 */
export function FailedPage() {
  const { t } = useTranslation('failed');
  // after-cursors of the pages visited: [null] is the first page.
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const page = cursors.length;
  const after = cursors[cursors.length - 1] ?? null;
  const query = useFailedDocuments({ page: { first: FAILED_PAGE_SIZE, after } });
  const data = query.data?.failedDocuments;

  const listHeadingRef = useRef<HTMLHeadingElement>(null);
  const refocusAfterRemoval = useRef(false);
  // Own successful retries whose removal the list has not shown yet.
  const [ownRetries, setOwnRetries] = useState(0);
  const onRetried = useCallback(() => {
    refocusAfterRemoval.current = true;
    setOwnRetries((count) => count + 1);
  }, []);
  const retry = useRetry({ onRetried });

  // State adjusted while rendering (no effect, no extra paint):
  // - a cursor the server no longer accepts: back to the first page;
  // - the last rows of a later page were retried away: the page before it.
  if (page > 1 && isApiError(query.error, 'invalid_cursor')) {
    setCursors([null]);
  } else if (page > 1 && data !== undefined && !query.isPlaceholderData && data.nodes.length === 0) {
    setCursors(cursors.slice(0, -1));
  }

  // Changes made elsewhere (another person, the pipeline) are announced politely; the
  // user's own retries are announced by their notification instead.
  const [announcement, setAnnouncement] = useState('');
  const [seenTotal, setSeenTotal] = useState<number | undefined>(undefined);
  const total = data?.totalCount;
  if (total !== undefined && total !== seenTotal) {
    setSeenTotal(total);
    if (seenTotal !== undefined) {
      if (total < seenTotal && ownRetries > 0) {
        setOwnRetries(Math.max(0, ownRetries - (seenTotal - total)));
      } else {
        setAnnouncement(total === 0 ? t('listEmptied') : t('listChanged', { count: total }));
      }
    }
  }

  // A retried row disappears with its button: keep the keyboard focus in the list.
  useEffect(() => {
    if (!refocusAfterRemoval.current || !data) return;
    const active = document.activeElement;
    if (active === null || active === document.body || !active.isConnected) {
      refocusAfterRemoval.current = false;
      listHeadingRef.current?.focus();
    }
  }, [data]);

  let content;
  if (query.isPending) {
    content = (
      <LoadingState label={t('loading')}>
        <Skeleton className="h-6 w-48" />
        <div className="flex flex-col gap-3 rounded-lg border border-border bg-surface p-4">
          {[0, 1, 2].map((row) => (
            <div key={row} className="flex flex-col gap-2 py-2 md:flex-row md:items-center md:gap-6">
              <Skeleton className="h-5 w-full md:w-1/4" />
              <Skeleton className="h-5 w-1/3 md:w-1/6" />
              <Skeleton className="h-5 w-2/3 md:w-1/3" />
              <Skeleton className="h-9 w-24 md:ml-auto" />
            </div>
          ))}
        </div>
      </LoadingState>
    );
  } else if (!data) {
    content = (
      <ErrorState error={query.error} retrying={query.isFetching} onRetry={() => void query.refetch()} />
    );
  } else if (data.totalCount === 0) {
    content = (
      <EmptyState
        icon={CircleCheck}
        title={t('empty.title')}
        body={t('empty.body')}
        action={
          <Link to="/" className={buttonClasses({ variant: 'secondary' })}>
            {t('empty.action')}
          </Link>
        }
      />
    );
  } else {
    content = (
      <div className="flex flex-col gap-4">
        <h2
          id={LIST_HEADING_ID}
          ref={listHeadingRef}
          tabIndex={-1}
          className="text-lg font-semibold text-fg focus-visible:outline-offset-4"
        >
          {t('count', { count: data.totalCount })}
        </h2>
        <div
          aria-busy={query.isPlaceholderData || undefined}
          className={cn('transition-opacity', query.isPlaceholderData && 'opacity-60')}
        >
          <FailedList documents={data.nodes} retry={retry} labelledBy={LIST_HEADING_ID} />
        </div>
        {data.totalCount > FAILED_PAGE_SIZE || page > 1 ? (
          <Pagination
            page={page}
            pageSize={FAILED_PAGE_SIZE}
            pageCount={data.nodes.length}
            total={data.totalCount}
            hasNext={data.pageInfo.hasNextPage}
            loading={query.isPlaceholderData}
            onPrevious={() => {
              setCursors((current) => (current.length > 1 ? current.slice(0, -1) : current));
            }}
            onNext={() => {
              const next = data.pageInfo.endCursor;
              if (next) setCursors((current) => [...current, next]);
            }}
          />
        ) : null}
      </div>
    );
  }

  return (
    <Page headingId="failed-heading" title={t('title')} description={t('description')}>
      <p role="status" aria-live="polite" className="sr-only">
        {announcement}
      </p>
      {content}
    </Page>
  );
}
