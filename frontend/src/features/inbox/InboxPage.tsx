import { useQueryClient } from '@tanstack/react-query';
import { FileUp, SearchX } from 'lucide-react';
import { useRef, useState, type RefObject } from 'react';
import { useTranslation } from 'react-i18next';

import { queryKeys } from '../../api/queryKeys';
import { useCurrentUser } from '../../auth/session';
import { Page } from '../../components/Page';
import { Button } from '../../components/ui/Button';
import { cn } from '../../components/ui/cn';
import { Notice } from '../../components/ui/Notice';
import { Pagination } from '../../components/ui/Pagination';
import { EmptyState, ErrorState, LoadingState } from '../../components/ui/States';
import { errorMessage } from '../../lib/codes';
import { DocumentCards, DocumentTable, ListSkeleton } from './DocumentList';
import { EMPTY_FILTERS, hasActiveFilters, PAGE_SIZE } from './filters';
import { FilterBar, StatusTabs } from './InboxFilters';
import { DropOverlay, UploadDialog, useWindowFileDrop } from './upload/UploadDialog';
import { UploadQueue } from './upload/uploadQueue';
import { useInboxDocuments, useInboxFilters, useMediaQuery } from './useInboxDocuments';
import { useLiveRows } from './useLiveRows';

/** The table layout starts here (Tailwind `md`); cards below. */
export const TABLE_MEDIA_QUERY = '(min-width: 48rem)';

const LIST_HEADING_ID = 'inbox-list-heading';

/**
 * Inbox, route `/`: every document the user may see, filtered on the server (status tabs
 * with counts, type, department for admins, search, received dates; all in the URL),
 * sorted and paged, kept live by the WebSocket invalidations, with uploads by button and
 * by dropping files anywhere on the page.
 */
export function InboxPage() {
  const { t } = useTranslation('inbox');
  const user = useCurrentUser();
  const showDepartment = user.role === 'admin';
  const queryClient = useQueryClient();

  const { filters, update } = useInboxFilters();
  const { query, dataKey, page, next, previous } = useInboxDocuments(filters);
  const data = query.data?.documents;
  // Documents this user uploaded from here: they skip the "keep still" rule of the list.
  const [ownUploads, setOwnUploads] = useState<ReadonlySet<string>>(() => new Set());
  const live = useLiveRows(data?.nodes, dataKey, ownUploads);
  const wide = useMediaQuery(TABLE_MEDIA_QUERY);

  const [uploadOpen, setUploadOpen] = useState(false);
  const headerUploadRef = useRef<HTMLButtonElement>(null);
  // Where focus goes back when the dialog closes: the button that opened it, or the
  // header's upload button (after a drop, or when the opener is gone).
  const openerRef = useRef<HTMLElement | null>(null);
  const openUpload = (opener: HTMLElement | null) => {
    openerRef.current = opener;
    setUploadOpen(true);
  };
  // Read by the dialog when it closes, so a gone opener falls back to the header's button.
  const [returnFocusTo] = useState<RefObject<HTMLElement | null>>(() => ({
    get current() {
      return openerRef.current?.isConnected ? openerRef.current : headerUploadRef.current;
    },
  }));
  const [queue] = useState(
    () =>
      new UploadQueue(({ id }) => {
        setOwnUploads((ids) => new Set([...ids, id]));
        // The `document.created` event does it too, a moment later.
        void queryClient.invalidateQueries({ queryKey: queryKeys.documents.lists });
      }),
  );
  const dragging = useWindowFileDrop((files) => {
    queue.add(files);
    // Dropped onto the open dialog: it stays as it is (and keeps where focus returns to).
    if (!uploadOpen) openUpload(null);
  });

  const listProps = {
    rows: live.rows,
    markOf: live.markOf,
    showDepartment,
    labelledBy: LIST_HEADING_ID,
    order: filters.order,
    onOrderChange: (order: typeof filters.order) => {
      update({ order });
    },
    containerProps: live.freezeHandlers,
  };

  let content;
  if (query.isLoadingError) {
    content = (
      <ErrorState
        title={t('list.loadFailed')}
        error={query.error}
        retrying={query.isFetching}
        onRetry={() => void query.refetch()}
      />
    );
  } else if (!data) {
    content = (
      <LoadingState label={t('list.loading')}>
        <ListSkeleton wide={wide} />
      </LoadingState>
    );
  } else if (data.nodes.length === 0) {
    content = hasActiveFilters(filters) ? (
      <EmptyState
        icon={SearchX}
        title={t('empty.filteredTitle')}
        body={t('empty.filteredBody')}
        action={
          <Button
            onClick={() => {
              update({ ...EMPTY_FILTERS, order: filters.order });
            }}
          >
            {t('filters.clear')}
          </Button>
        }
      />
    ) : (
      <EmptyState title={t('empty.title')} body={t('empty.body')} action={
          <Button
            variant="primary"
            icon={FileUp}
            onClick={(event) => {
              openUpload(event.currentTarget);
            }}
          >
            {t('empty.action')}
          </Button>
        }
      />
    );
  } else {
    content = wide ? <DocumentTable {...listProps} /> : <DocumentCards {...listProps} />;
  }

  return (
    <Page headingId="inbox-heading" title={t('title')} description={t('description')} actions={
        <Button
          ref={headerUploadRef}
          variant="primary"
          icon={FileUp}
          onClick={(event) => {
            openUpload(event.currentTarget);
          }}
        >
          {t('upload.button')}
        </Button>
      }
    >
      <div className="flex flex-col gap-4">
        <StatusTabs
          value={filters.status}
          counts={data?.statusCounts ?? null}
          onChange={(status) => {
            update({ status });
          }}
        />
        <div role="group" aria-label={t('filters.reviewLabel')} className="flex flex-wrap gap-2">
          <Button aria-pressed={filters.assignedToMe} variant={filters.assignedToMe ? 'primary' : 'secondary'} onClick={() => {
            update({ assignedToMe: !filters.assignedToMe, status: null });
          }}>
            {t('filters.mine')}
          </Button>
          <Button aria-pressed={filters.reviewOverdue} variant={filters.reviewOverdue ? 'primary' : 'secondary'} onClick={() => {
            update({ reviewOverdue: !filters.reviewOverdue, status: null });
          }}>
            {t('filters.overdue')}
          </Button>
        </div>
        <FilterBar filters={filters} update={update} showDepartment={showDepartment} />
      </div>

      <section aria-labelledby={LIST_HEADING_ID} className="flex flex-col gap-4">
        <h2 id={LIST_HEADING_ID} className="sr-only">
          {t('list.label')}
        </h2>
        {/* Live changes of the rows, read out without moving focus. */}
        <p role="status" className="sr-only" data-testid="inbox-live">
          {live.announcement}
        </p>
        {query.isRefetchError ? (
          <Notice tone="warning" title={t('list.loadFailed')}>
            {errorMessage(query.error)}
          </Notice>
        ) : null}
        <div
          aria-busy={query.isPlaceholderData || undefined}
          className={cn('transition-opacity', query.isPlaceholderData && 'opacity-60')}
        >
          {content}
        </div>
        {data && data.totalCount > 0 ? (
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            pageCount={data.nodes.length}
            total={data.totalCount}
            hasNext={data.pageInfo.hasNextPage}
            loading={query.isPlaceholderData}
            onPrevious={previous}
            onNext={next}
          />
        ) : null}
      </section>

      <UploadDialog
        open={uploadOpen}
        onOpenChange={setUploadOpen}
        queue={queue}
        dragging={dragging}
        returnFocusTo={returnFocusTo}
      />
      {dragging && !uploadOpen ? <DropOverlay /> : null}
    </Page>
  );
}
