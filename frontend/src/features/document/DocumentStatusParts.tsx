// The facts about a document under its name, and the one notice that says where it stands
// (failed, rejected, approved, still processing).
import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';

import { PROCESSING_STATUSES, type DocumentStatus, type Stage } from '../../api/enums';
import { StatusBadge } from '../../components/ui/Badge';
import { cn } from '../../components/ui/cn';
import { Notice } from '../../components/ui/Notice';
import { useEnumLabel } from '../../lib/codes';
import { formatDateTime } from '../../lib/format';
import { currentLanguage } from '../../lib/i18n';
import type { DetailDocument } from './fieldStates';
import { usePathLabel } from './usePathLabel';

function Fact({ term, children, className }: { term: string; children: ReactNode; className?: string }) {
  return (
    <div className={cn('flex min-w-0 flex-col gap-0.5', className)}>
      <dt className="text-sm text-fg-muted">{term}</dt>
      <dd className="break-words text-fg">{children}</dd>
    </div>
  );
}

export function DocumentFacts({ document }: { document: DetailDocument }) {
  const { t } = useTranslation('document');
  const label = useEnumLabel();
  const language = currentLanguage();
  return (
    <dl
      aria-label={t('meta.label')}
      className="grid grid-cols-2 gap-x-6 gap-y-3 rounded-lg border border-border bg-surface px-4 py-3 sm:grid-cols-3 xl:flex xl:flex-wrap xl:gap-x-8"
    >
      <Fact term={t('meta.status')}>
        {/* `wrap`: a long translated status is never cut off in its column. */}
        <StatusBadge status={document.status} wrap />
      </Fact>
      <Fact term={t('meta.type')}>
        {document.docType ? label('DocType', document.docType) : <span className="text-fg-muted">{t('meta.notClassified')}</span>}
      </Fact>
      <Fact term={t('meta.department')}>
        {document.department ? label('Department', document.department) : <span className="text-fg-muted">{t('meta.none')}</span>}
      </Fact>
      <Fact term={t('meta.received')}>
        <time dateTime={document.receivedAt}>{formatDateTime(document.receivedAt, language)}</time>
      </Fact>
      <Fact term={t('meta.source')}>
        {document.contentKind ? label('ContentKind', document.contentKind) : <span className="text-fg-muted">{t('meta.notRead')}</span>}
      </Fact>
      {document.uploadedBy ? <Fact term={t('meta.uploadedBy')}>{document.uploadedBy.displayName}</Fact> : null}
      <Fact term={t('meta.version')}>
        <span className="tabular-nums">{document.version}</span>
      </Fact>
    </dl>
  );
}

/** The stage that takes a processing status as its input: what a stuck retry queues again. */
const STAGE_OF_PROCESSING_STATUS: Partial<Record<DocumentStatus, Stage>> = {
  RECEIVED: 'text',
  TEXT_READY: 'classify',
  CLASSIFIED: 'extract',
  EXTRACTED: 'validate',
};

/** Whether `retry` on this document queues its stage again (stuck) rather than resuming a failure. */
export function isStuckRetry(document: Pick<DetailDocument, 'status' | 'availableActions'>): boolean {
  return (PROCESSING_STATUSES as readonly string[]).includes(document.status) && document.availableActions.includes('retry');
}

/** Where the document stands, when that is not "waiting for review". */
export function DocumentStatusNotice({ document }: { document: DetailDocument }) {
  const { t } = useTranslation('document');
  const label = useEnumLabel();
  const pathLabel = usePathLabel();
  const language = currentLanguage();
  const { status, failure, review } = document;

  if (status === 'FAILED' && failure) {
    return (
      <Notice tone="danger" title={t('status.failedTitle', { stage: label('Stage', failure.stage) })}>
        <p>
          {t('status.failedBody', {
            error: label('StageErrorCode', failure.errorCode),
            count: failure.attempts,
            at: formatDateTime(failure.at, language),
          })}
        </p>
        {document.availableActions.includes('retry') ? <p className="mt-1">{t('status.failedNext')}</p> : null}
      </Notice>
    );
  }
  if (status === 'REJECTED' && review) {
    return (
      <Notice
        tone="neutral"
        title={t('status.rejectedTitle', { reason: review.rejectionReason ? label('RejectionReason', review.rejectionReason) : '' })}
      >
        <p>
          {t('status.decidedBy', {
            who: review.reviewer?.displayName ?? t('status.deletedUser'),
            at: formatDateTime(review.reviewedAt, language),
          })}
        </p>
        {review.note ? <p className="mt-1">{t('status.note', { note: review.note })}</p> : null}
      </Notice>
    );
  }
  if (status === 'APPROVED' || status === 'EXPORTED') {
    const exported = status === 'EXPORTED';
    if (!review) {
      return (
        <Notice tone="success" title={exported ? t('status.exportedTitle') : t('status.approvedTitle')}>
          {t('status.approvedAutomatically')}
        </Notice>
      );
    }
    return (
      <Notice tone="success" title={exported ? t('status.exportedTitle') : t('status.approvedTitle')}>
        <p>
          {t('status.decidedBy', {
            who: review.reviewer?.displayName ?? t('status.deletedUser'),
            at: formatDateTime(review.reviewedAt, language),
          })}
        </p>
        <p className="mt-1">
          {review.correctedFields.length > 0
            ? t('status.corrected', {
                count: review.correctedFields.length,
                fields: review.correctedFields.map(pathLabel).join(', '),
              })
            : t('status.notCorrected')}
        </p>
      </Notice>
    );
  }
  if (isStuckRetry(document)) {
    // Only an admin gets `retry` here: the status has not changed for over 15 minutes.
    const stage = STAGE_OF_PROCESSING_STATUS[status];
    return (
      <Notice tone="warning" title={t('status.stuckTitle')}>
        <p>
          {t('status.stuckBody', {
            status: label('DocumentStatus', status),
            at: formatDateTime(document.updatedAt, language),
          })}
        </p>
        {stage ? <p className="mt-1">{t('status.stuckNext', { stage: label('Stage', stage) })}</p> : null}
      </Notice>
    );
  }
  if ((PROCESSING_STATUSES as readonly string[]).includes(status)) {
    return (
      <Notice tone="info" role="status" title={t('status.processingTitle')}>
        {t('status.processingBody', { status: label('DocumentStatus', status) })}
      </Notice>
    );
  }
  return null;
}
