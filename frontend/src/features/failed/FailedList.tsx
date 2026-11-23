// The rows of the Errors view: a table from 768 px, cards below (same content, same
// actions). Both are rendered; CSS shows one, so only one is in the accessibility tree.
import { CircleAlert, RotateCw, TriangleAlert } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { Button } from '../../components/ui/Button';
import { cn } from '../../components/ui/cn';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeaderCell,
  TableRow,
  TableScroller,
} from '../../components/ui/Table';
import { TextLink } from '../../components/ui/TextLink';
import { TONE_CLASSES } from '../../components/ui/tones';
import { enumLabel, errorMessage } from '../../lib/codes';
import { formatCount, formatDateTime } from '../../lib/format';
import { currentLanguage } from '../../lib/i18n';
import { technicalMessage, type FailedDocumentRow } from './useFailedDocuments';
import type { RetryState } from './useRetry';

interface FailedListProps {
  documents: readonly FailedDocumentRow[];
  retry: RetryState;
  /** id of the heading that names the list (the table's scroll region uses it). */
  labelledBy: string;
}

export function FailedList({ documents, retry, labelledBy }: FailedListProps) {
  return (
    <>
      <div className="hidden md:block">
        <FailedTable documents={documents} retry={retry} labelledBy={labelledBy} />
      </div>
      <ul aria-labelledby={labelledBy} className="flex flex-col gap-3 md:hidden">
        {documents.map((document) => (
          <li key={document.id}>
            <FailedCard document={document} retry={retry} />
          </li>
        ))}
      </ul>
    </>
  );
}

function FailedTable({ documents, retry, labelledBy }: FailedListProps) {
  const { t } = useTranslation('failed');
  const language = currentLanguage();
  return (
    <TableScroller labelledBy={labelledBy}>
      <Table aria-labelledby={labelledBy}>
        <TableHead>
          <TableRow>
            <TableHeaderCell className="min-w-44">{t('columns.document')}</TableHeaderCell>
            <TableHeaderCell>{t('columns.stage')}</TableHeaderCell>
            <TableHeaderCell className="min-w-64">{t('columns.reason')}</TableHeaderCell>
            <TableHeaderCell>{t('columns.lastAttempt')}</TableHeaderCell>
            <TableHeaderCell className="text-right">
              <span className="sr-only">{t('columns.actions')}</span>
            </TableHeaderCell>
          </TableRow>
        </TableHead>
        <TableBody>
          {documents.map((document) => (
            <TableRow key={document.id} className="align-top">
              <TableCell>
                <DocumentName document={document} />
              </TableCell>
              <TableCell className="whitespace-nowrap">
                {document.failure ? enumLabel('Stage', document.failure.stage) : null}
              </TableCell>
              <TableCell>
                <Reason document={document} />
              </TableCell>
              <TableCell className="whitespace-nowrap">
                {document.failure ? (
                  <div className="flex flex-col gap-0.5">
                    <time dateTime={document.failure.at}>{formatDateTime(document.failure.at, language)}</time>
                    <span className="text-sm text-fg-muted">{t('attemptsCount', { count: document.failure.attempts })}</span>
                  </div>
                ) : null}
              </TableCell>
              <TableCell className="text-right">
                <RetryAction document={document} retry={retry} size="sm" />
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </TableScroller>
  );
}

function FailedCard({ document, retry }: { document: FailedDocumentRow; retry: RetryState }) {
  const { t } = useTranslation('failed');
  const language = currentLanguage();
  const { failure } = document;
  return (
    <article className="flex flex-col gap-4 rounded-lg border border-border bg-surface p-4">
      <DocumentName document={document} />
      <Reason document={document} />
      {failure ? (
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-[0.9375rem]">
          <dt className="text-fg-muted">{t('stageLabel')}</dt>
          <dd>{enumLabel('Stage', failure.stage)}</dd>
          <dt className="text-fg-muted">{t('attemptsLabel')}</dt>
          <dd className="tabular-nums">{formatCount(failure.attempts, language)}</dd>
          <dt className="text-fg-muted">{t('lastAttemptLabel')}</dt>
          <dd>
            <time dateTime={failure.at}>{formatDateTime(failure.at, language)}</time>
          </dd>
        </dl>
      ) : null}
      <RetryAction document={document} retry={retry} size="md" />
    </article>
  );
}

/** The file name as a link to the document, with its type and department under it. */
function DocumentName({ document }: { document: FailedDocumentRow }) {
  const { t } = useTranslation('failed');
  const type = document.docType
    ? [enumLabel('DocType', document.docType), document.department ? enumLabel('Department', document.department) : null]
        .filter(Boolean)
        .join(' · ')
    : t('typeNotYetKnown');
  return (
    <div className="flex min-w-0 flex-col gap-0.5">
      <TextLink to={`/documents/${encodeURIComponent(document.id)}`} className="break-words [overflow-wrap:anywhere]">
        {document.file.filename}
      </TextLink>
      <span className="text-sm text-fg-muted">{type}</span>
    </div>
  );
}

/** What went wrong: the error (icon + text), what to do, and for admins the technical text. */
function Reason({ document }: { document: FailedDocumentRow }) {
  const { t } = useTranslation('failed');
  const failure = document.failure;
  if (!failure) return null;
  // What to do, per error code; a code added to the contract later simply has no hint.
  const hints: Partial<Record<string, string>> = t('hints', { returnObjects: true });
  const hint = hints[failure.errorCode] ?? null;
  const technical = technicalMessage(document);
  return (
    <div className="flex min-w-0 flex-col items-start gap-1.5">
      {/* Not the kit's Badge: that one truncates, and a reason must never be cut off. */}
      <span
        className={cn(
          'inline-flex max-w-full items-start gap-1.5 rounded-md border px-2 py-0.5 text-[0.8125rem] leading-5 font-medium',
          TONE_CLASSES.danger,
        )}
      >
        <TriangleAlert aria-hidden="true" className="mt-[3px] size-3.5 shrink-0" />
        <span>{enumLabel('StageErrorCode', failure.errorCode)}</span>
      </span>
      {hint ? <p className="text-sm text-fg-muted">{hint}</p> : null}
      {technical ? (
        <p className="w-full rounded-md bg-surface-muted px-2 py-1.5 text-xs text-fg-muted">
          <span className="font-sans font-medium">{t('technicalMessage')}: </span>
          <span lang="en" className="font-mono break-words [overflow-wrap:anywhere]">
            {technical}
          </span>
        </p>
      ) : null}
    </div>
  );
}

function RetryAction({ document, retry, size }: { document: FailedDocumentRow; retry: RetryState; size: 'sm' | 'md' }) {
  const { t } = useTranslation('failed');
  if (!document.availableActions.includes('retry')) {
    return (
      <span className="text-fg-muted">
        <span aria-hidden="true">–</span>
        <span className="sr-only">{t('noActions')}</span>
      </span>
    );
  }
  const error = retry.errors.get(document.id);
  return (
    <div className={cn('flex flex-col gap-1.5', size === 'sm' ? 'items-end' : 'items-stretch')}>
      <Button
        size={size}
        icon={RotateCw}
        loading={retry.pending.has(document.id)}
        aria-label={t('retryFor', { filename: document.file.filename })}
        onClick={() => {
          retry.retry(document);
        }}
      >
        {t('retry')}
      </Button>
      {error ? (
        <p role="alert" className={cn('flex items-start gap-1.5 text-sm text-danger', size === 'sm' && 'max-w-56 text-left')}>
          <CircleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
          <span>
            <span className="font-medium">{t('retryFailed')}. </span>
            {errorMessage(error)}
          </span>
        </p>
      ) : null}
    </div>
  );
}
