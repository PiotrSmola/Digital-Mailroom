import { ArrowLeft, FileQuestion, FileX } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Link, useParams } from 'react-router';

import { useDocumentRemoved } from '../../api/liveUpdates';
import { Page } from '../../components/Page';
import { EmptyState, ErrorState, LoadingState, Skeleton } from '../../components/ui/States';
import { TextLink } from '../../components/ui/TextLink';
import { buttonClasses } from '../../components/ui/styles';
import { DocumentDetail } from './DocumentDetail';
import { useDocumentDetail } from './useDocumentDetail';

/** URL parameters of the document route (`/documents/:id`). */
export type DocumentRouteParams = 'id';

function BackLink() {
  const { t } = useTranslation('document');
  return (
    <TextLink to="/" standalone className="self-start">
      <ArrowLeft aria-hidden="true" className="size-4" />
      {t('back')}
    </TextLink>
  );
}

function DetailSkeleton() {
  const { t } = useTranslation('document');
  return (
    <LoadingState label={t('loading')}>
      <Skeleton className="h-20 w-full" />
      <div className="grid gap-6 lg:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
        <Skeleton className="aspect-[1/1.2] w-full" />
        <div className="flex flex-col gap-4">
          <Skeleton className="h-24 w-full" />
          <Skeleton className="h-6 w-1/3" />
          <Skeleton className="h-11 w-full" />
          <Skeleton className="h-11 w-full" />
          <Skeleton className="h-11 w-2/3" />
        </div>
      </div>
    </LoadingState>
  );
}

/**
 * Document details, route `/documents/:id`: the review screen. Reads `document(id)`
 * (useDocumentDetail); a null answer is "no longer available to you" when the document
 * left the user's scope while the panel was open (useDocumentRemoved), else "not found".
 */
export function DocumentPage() {
  const { t } = useTranslation('document');
  const { id = '' } = useParams<DocumentRouteParams>();
  const query = useDocumentDetail(id);
  const removed = useDocumentRemoved(id);
  const document = query.data?.document;

  if (document) {
    return (
      <Page headingId="document-heading" title={document.file.filename} before={<BackLink />}>
        {/* Keyed by id: another document starts with a fresh form. */}
        <DocumentDetail key={document.id} document={document} />
      </Page>
    );
  }

  if (query.isPending) {
    return (
      <Page headingId="document-heading" title={t('title')} before={<BackLink />}>
        <DetailSkeleton />
      </Page>
    );
  }

  if (query.isError) {
    return (
      <Page headingId="document-heading" title={t('title')} before={<BackLink />}>
        <ErrorState
          error={query.error}
          onRetry={() => void query.refetch()}
          retrying={query.isFetching}
        />
      </Page>
    );
  }

  const title = removed ? t('removed.title') : t('notFound.title');
  return (
    <Page headingId="document-heading" title={title}>
      <EmptyState
        icon={removed ? FileX : FileQuestion}
        title={removed ? t('removed.heading') : t('notFound.heading')}
        body={removed ? t('removed.body') : t('notFound.body')}
        action={
          <Link to="/" className={buttonClasses({ variant: 'secondary' })}>
            {t('back')}
          </Link>
        }
      />
    </Page>
  );
}
