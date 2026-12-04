// The review journal: who did what to the document, newest first, each change as
// "field: before → after" (docs/api/README.md, "Review history"). Pages of 20 by
// `sequence`; the action is a `ReviewAction` and every value is a backend string.
import { useInfiniteQuery } from '@tanstack/react-query';
import { ArrowRight } from 'lucide-react';
import { useId } from 'react';
import { useTranslation } from 'react-i18next';

import type { DocType, Department, DocumentStatus, RejectionReason, Stage } from '../../api/enums';
import { gqlRequest } from '../../api/graphql';
import { queryKeys } from '../../api/queryKeys';
import { Button } from '../../components/ui/Button';
import { Notice } from '../../components/ui/Notice';
import { enumLabel, errorMessage } from '../../lib/codes';
import { formatDate, formatDateTime } from '../../lib/format';
import { currentLanguage } from '../../lib/i18n';
import { DocumentReviewHistoryDocument, type DocumentReviewHistoryQuery } from './documentDetail.generated';
import { formatFieldValue, kindOfPath } from './fields';
import { SectionHeading } from './SectionHeading';
import { usePathLabel } from './usePathLabel';

type Entry = DocumentReviewHistoryQuery['reviewHistory']['entries'][number];
type Change = Entry['changes'][number];

const PATHS = ['status', 'docType', 'department', 'assignee', 'dueOn', 'reason', 'note', 'stage'] as const;
const includes = <T extends string>(values: readonly T[], candidate: string): candidate is T =>
  (values as readonly string[]).includes(candidate);

/**
 * The changes as shown: the assignee's two paths (`assignee.id`, `assignee.displayName`)
 * become one row with the names. Only when the names did not change (two people with the
 * same name) does the row fall back to the ids, which tell them apart.
 */
export function journalRows(changes: readonly Change[]): Change[] {
  const rows: Change[] = [];
  const name = changes.find((change) => change.path === 'assignee.displayName');
  const id = changes.find((change) => change.path === 'assignee.id');
  for (const change of changes) {
    if (change.path === 'assignee.id' || change.path === 'assignee.displayName') {
      if (rows.some((row) => row.path === 'assignee')) continue;
      const source = name ?? id ?? change;
      rows.push({ ...source, path: 'assignee' });
      continue;
    }
    rows.push(change);
  }
  return rows;
}

export function ReviewJournal({ id }: { id: string }) {
  const { t } = useTranslation(['document', 'contract']);
  const heading = useId();
  const pathLabel = usePathLabel();
  const language = currentLanguage();
  const query = useInfiniteQuery({
    queryKey: queryKeys.documents.reviewHistory(id),
    initialPageParam: null as number | null,
    queryFn: ({ pageParam, signal }) => gqlRequest(DocumentReviewHistoryDocument, { id, beforeSequence: pageParam }, signal),
    getNextPageParam: (page) => page.reviewHistory.nextBeforeSequence ?? undefined,
  });
  const entries = query.data?.pages.flatMap((page) => page.reviewHistory.entries) ?? [];

  const nameOf = (path: string) => {
    if (path.startsWith('invoice.')) return pathLabel(path.slice('invoice.'.length));
    return includes(PATHS, path) ? t(`journal.fields.${path}`) : path;
  };
  /** A value as text, or null for an empty one (shown as a dash). */
  const valueOf = (path: string, value: string | null | undefined): string | null => {
    if (value == null || value === '') {
      if (path === 'assignee') return t('assignment.unassigned');
      if (path === 'dueOn') return t('assignment.noDueDate');
      return null;
    }
    switch (path) {
      case 'status':
        return enumLabel('DocumentStatus', value as DocumentStatus);
      case 'docType':
        return enumLabel('DocType', value as DocType);
      case 'department':
        return enumLabel('Department', value as Department);
      case 'stage':
        return enumLabel('Stage', value as Stage);
      case 'reason':
        return enumLabel('RejectionReason', value as RejectionReason);
      case 'dueOn':
        return formatDate(value, language);
      default: {
        if (!path.startsWith('invoice.')) return value;
        const kind = kindOfPath(path.slice('invoice.'.length));
        return (
          formatFieldValue(kind, kind === 'paid' ? value === 'true' : value, language, {
            paid: t('payment.paid'),
            unpaid: t('payment.unpaid'),
          }) ?? value
        );
      }
    }
  };
  const shown = (text: string | null) =>
    text ?? (
      <>
        <span aria-hidden="true">—</span>
        <span className="sr-only">{t('journal.emptyValue')}</span>
      </>
    );

  return (
    <section aria-labelledby={heading} className="flex flex-col gap-3">
      <SectionHeading level={2} id={heading}>
        {t('journal.title')}
      </SectionHeading>
      {query.isPending ? (
        <p role="status" className="text-sm text-fg-muted">
          {t('journal.loading')}
        </p>
      ) : null}
      {query.isError ? (
        <Notice tone="warning" role="status">
          <p>{errorMessage(query.error)}</p>
          <Button size="sm" className="mt-2" onClick={() => { void query.refetch(); }}>
            {t('journal.retry')}
          </Button>
        </Notice>
      ) : null}
      {query.isSuccess && entries.length === 0 ? <p className="text-sm text-fg-muted">{t('journal.empty')}</p> : null}
      {entries.length > 0 ? (
        <ol className="flex flex-col gap-3">
          {entries.map((entry) => {
            const rows = journalRows(entry.changes);
            return (
              <li key={entry.sequence} className="flex flex-col gap-2 rounded-lg border border-border bg-surface p-3">
                <p className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-0.5">
                  <span className="font-semibold text-fg">{enumLabel('ReviewAction', entry.action)}</span>
                  <span className="text-sm text-fg-muted">
                    <span className="wrap-anywhere text-fg">{entry.actorName}</span>
                    <span aria-hidden="true"> · </span>
                    <span className="sr-only">, </span>
                    <time dateTime={entry.at}>{formatDateTime(entry.at, language)}</time>
                  </span>
                </p>
                {rows.length > 0 ? (
                  <dl className="flex flex-col text-sm">
                    {rows.map((change) => (
                      <div
                        key={change.path}
                        className="grid gap-x-4 gap-y-0.5 border-t border-border py-1.5 last:pb-0 sm:grid-cols-[minmax(9rem,14rem)_1fr]"
                      >
                        <dt className="text-fg-muted">{nameOf(change.path)}</dt>
                        <dd className="flex flex-wrap items-center gap-x-2 wrap-anywhere">
                          <span className="text-fg-muted">{shown(valueOf(change.path, change.before))}</span>
                          <ArrowRight aria-hidden="true" className="size-3.5 shrink-0 text-fg-muted" />
                          <span className="sr-only">{t('journal.changedTo')}</span>
                          <span className="font-medium text-fg">{shown(valueOf(change.path, change.after))}</span>
                        </dd>
                      </div>
                    ))}
                  </dl>
                ) : null}
              </li>
            );
          })}
        </ol>
      ) : null}
      {query.hasNextPage ? (
        <Button className="self-start" loading={query.isFetchingNextPage} onClick={() => { void query.fetchNextPage(); }}>
          {t('journal.more')}
        </Button>
      ) : null}
    </section>
  );
}
