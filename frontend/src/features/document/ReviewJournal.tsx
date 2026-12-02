import { useInfiniteQuery } from '@tanstack/react-query';
import { useId } from 'react';
import { useTranslation } from 'react-i18next';

import type { Department, DocType, DocumentStatus, RejectionReason, Stage } from '../../api/enums';
import { gqlRequest } from '../../api/graphql';
import { queryKeys } from '../../api/queryKeys';
import { Button } from '../../components/ui/Button';
import { Notice } from '../../components/ui/Notice';
import { enumLabel, errorMessage } from '../../lib/codes';
import { formatDate, formatDateTime } from '../../lib/format';
import { currentLanguage } from '../../lib/i18n';
import { formatFieldValue, kindOfPath } from './fields';
import { DocumentReviewHistoryDocument } from './documentDetail.generated';
import { SectionHeading } from './SectionHeading';
import { usePathLabel } from './usePathLabel';

const ACTIONS = ['assign', 'approve', 'reject', 'retry', 'reclassify'] as const;
const PATHS = ['status', 'docType', 'department', 'assignee', 'dueOn', 'reason', 'note', 'stage'] as const;
const includes = <T extends string>(values: readonly T[], candidate: string): candidate is T =>
  (values as readonly string[]).includes(candidate);

export function ReviewJournal({ id }: { id: string }) {
  const { t } = useTranslation('document');
  const heading = useId();
  const pathLabel = usePathLabel();
  const language = currentLanguage();
  const query = useInfiniteQuery({
    queryKey: queryKeys.documents.reviewHistory(id),
    initialPageParam: null as number | null,
    queryFn: ({ pageParam, signal }) => gqlRequest(DocumentReviewHistoryDocument, { id, beforeVersion: pageParam }, signal),
    getNextPageParam: (page) => page.reviewHistory.nextBeforeVersion ?? undefined,
  });
  const entries = query.data?.pages.flatMap((page) => page.reviewHistory.entries) ?? [];

  const nameOf = (path: string) => {
    if (path.startsWith('invoice.')) return pathLabel(path.slice('invoice.'.length));
    return includes(PATHS, path) ? t(`journal.fields.${path}`) : path;
  };
  const valueOf = (path: string, value: string | null | undefined) => {
    if (value == null) return t('journal.emptyValue');
    switch (path) {
      case 'status': return enumLabel('DocumentStatus', value as DocumentStatus);
      case 'docType': return enumLabel('DocType', value as DocType);
      case 'department': return enumLabel('Department', value as Department);
      case 'stage': return enumLabel('Stage', value as Stage);
      case 'reason': return enumLabel('RejectionReason', value as RejectionReason);
      case 'dueOn': return formatDate(value, language);
      default: {
        if (!path.startsWith('invoice.')) return value;
        const kind = kindOfPath(path.slice('invoice.'.length));
        return formatFieldValue(kind, kind === 'paid' ? value === 'true' : value, language, {
          paid: t('payment.paid'), unpaid: t('payment.unpaid'),
        }) ?? value;
      }
    }
  };

  return (
    <section aria-labelledby={heading} className="space-y-3">
      <SectionHeading level={2} id={heading}>{t('journal.title')}</SectionHeading>
      {query.isPending ? <p role="status" className="text-sm text-fg-muted">{t('journal.loading')}</p> : null}
      {query.isError ? (
        <Notice tone="warning" role="status">
          <p>{errorMessage(query.error)}</p>
          <Button size="sm" className="mt-2" onClick={() => { void query.refetch(); }}>{t('journal.retry')}</Button>
        </Notice>
      ) : null}
      {query.isSuccess && entries.length === 0 ? <p className="text-sm text-fg-muted">{t('journal.empty')}</p> : null}
      {entries.length > 0 ? (
        <ol className="flex flex-col gap-3">
          {entries.map((entry) => (
            <li key={entry.version} className="space-y-2 rounded-lg border border-border p-3">
              <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                <span className="font-medium">{includes(ACTIONS, entry.action) ? t(`journal.actions.${entry.action}`) : t('journal.actions.other')}</span>
                <span className="wrap-anywhere">{entry.actorName}</span>
                <time dateTime={entry.at} className="text-sm text-fg-muted">{formatDateTime(entry.at, language)}</time>
              </div>
              {entry.changes.length > 0 ? (
                <dl className="space-y-2 text-sm">
                  {entry.changes.map((change) => (
                    <div className="grid gap-1 border-t border-border pt-2 sm:grid-cols-3 sm:gap-3" key={change.path}>
                      <dt className="font-medium">{nameOf(change.path)}</dt>
                      <dd className="wrap-anywhere"><span className="text-fg-muted">{t('journal.before')} </span>{valueOf(change.path, change.before)}</dd>
                      <dd className="wrap-anywhere"><span className="text-fg-muted">{t('journal.after')} </span>{valueOf(change.path, change.after)}</dd>
                    </div>
                  ))}
                </dl>
              ) : null}
            </li>
          ))}
        </ol>
      ) : null}
      {query.hasNextPage ? (
        <Button loading={query.isFetchingNextPage} onClick={() => { void query.fetchNextPage(); }}>{t('journal.more')}</Button>
      ) : null}
    </section>
  );
}
