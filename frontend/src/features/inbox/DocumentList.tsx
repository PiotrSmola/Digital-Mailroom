// The rows of the inbox: a table from 768 px, cards below. In both, the file name is the
// link to the document and its click area covers the whole row or card.
import type { HTMLAttributes } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';

import type { DocumentOrder } from '../../api/enums';
import { StatusBadge } from '../../components/ui/Badge';
import { cn } from '../../components/ui/cn';
import { Skeleton } from '../../components/ui/States';
import { formatDate } from '../../lib/format';
import { currentLanguage } from '../../lib/i18n';
import {
  SortableHeaderCell,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeaderCell,
  TableRow,
  TableScroller,
  type SortDirection,
} from '../../components/ui/Table';
import { FileKindIcon, markClasses, NewMarker, NoValue, useRowText, WithRole } from './rowParts';
import type { Row, RowMark } from './useLiveRows';

/** The link that covers its row/card (`relative` parent); the parent shows the focus ring. */
const STRETCHED_LINK = cn(
  'font-medium text-fg no-underline wrap-anywhere hover:text-fg',
  "after:absolute after:inset-0 after:content-['']",
  'focus-visible:outline-none',
);
const FOCUS_WITHIN = 'has-[a:focus-visible]:outline-2 has-[a:focus-visible]:outline-focus has-[a:focus-visible]:-outline-offset-2';

export const documentPath = (id: string): string => `/documents/${encodeURIComponent(id)}`;

interface DocumentListProps {
  rows: readonly Row[];
  markOf: (id: string) => RowMark | undefined;
  showDepartment: boolean;
  /** id of the (visually hidden) heading naming the list. */
  labelledBy: string;
  order: DocumentOrder;
  onOrderChange: (order: DocumentOrder) => void;
  /** Props for the list container (pointer handlers that keep the rows still). */
  containerProps?: HTMLAttributes<HTMLElement>;
}

export function DocumentTable({ rows, markOf, showDepartment, labelledBy, order, onOrderChange, containerProps }: DocumentListProps) {
  const { t } = useTranslation('inbox');
  const text = useRowText();
  const direction: SortDirection | null =
    order === 'received_at_desc' ? 'descending' : order === 'received_at_asc' ? 'ascending' : null;

  return (
    <TableScroller labelledBy={labelledBy}>
      <Table>
        <TableHead>
          <TableRow>
            <TableHeaderCell>{t('list.columns.document')}</TableHeaderCell>
            <TableHeaderCell>{t('list.columns.status')}</TableHeaderCell>
            <TableHeaderCell>{t('list.columns.counterparty')}</TableHeaderCell>
            <TableHeaderCell className="text-right">{t('list.columns.gross')}</TableHeaderCell>
            <SortableHeaderCell
              label={t('list.columns.received')}
              direction={direction}
              onSort={() => {
                onOrderChange(direction === 'descending' ? 'received_at_asc' : 'received_at_desc');
              }}
            />
          </TableRow>
        </TableHead>
        <TableBody {...containerProps}>
          {rows.map((row) => {
            const mark = markOf(row.id);
            const facts = text(row);
            return (
              <TableRow
                key={row.id}
                data-mark={mark}
                className={cn('group relative hover:bg-surface-muted', markClasses(mark), FOCUS_WITHIN)}
              >
                <TableCell className="max-w-[24rem] min-w-[16rem]">
                  <div className="flex items-start gap-3">
                    <FileKindIcon contentType={row.file.contentType} className="mt-0.5" />
                    <div className="min-w-0">
                      <Link to={documentPath(row.id)} className={cn(STRETCHED_LINK, 'group-hover:underline')}>
                        {row.file.filename}
                      </Link>
                      <NewMarker mark={mark} />
                      <p className="text-sm text-fg-muted">
                        {facts.docType}
                        {showDepartment ? <DepartmentText>{facts.department}</DepartmentText> : null}
                      </p>
                      <AssignmentLine row={row} />
                    </div>
                  </div>
                </TableCell>
                <TableCell>
                  <StatusBadge status={row.status} />
                </TableCell>
                <TableCell className="max-w-[16rem] min-w-[11rem]">
                  {facts.counterparty ? (
                    <p className="wrap-break-word">
                      <WithRole value={facts.counterparty} />
                    </p>
                  ) : (
                    <NoValue />
                  )}
                  {facts.number ? (
                    <p className="text-sm wrap-anywhere text-fg-muted">
                      <WithRole value={facts.number} />
                    </p>
                  ) : null}
                </TableCell>
                <TableCell className="text-right whitespace-nowrap tabular-nums">{facts.gross ?? <NoValue />}</TableCell>
                <TableCell className="whitespace-nowrap">{facts.received}</TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>
    </TableScroller>
  );
}

export function DocumentCards({ rows, markOf, showDepartment, labelledBy, containerProps }: DocumentListProps) {
  const { t } = useTranslation('inbox');
  const text = useRowText();
  return (
    <ul aria-labelledby={labelledBy} className="flex flex-col gap-3" {...containerProps}>
      {rows.map((row) => {
        const mark = markOf(row.id);
        const facts = text(row);
        return (
          <li
            key={row.id}
            data-mark={mark}
            className={cn(
              'relative flex flex-col gap-2.5 rounded-lg border p-4 hover:border-border-strong',
              // cn() does not merge classes: the card's own background only without a mark.
              mark ? 'border-info-border' : 'border-border bg-surface',
              markClasses(mark),
              FOCUS_WITHIN,
            )}
          >
            <div className="flex items-start gap-3">
              <FileKindIcon contentType={row.file.contentType} className="mt-0.5" />
              <div className="min-w-0 flex-1">
                <Link to={documentPath(row.id)} className={STRETCHED_LINK}>
                  {row.file.filename}
                </Link>
                <NewMarker mark={mark} />
                <p className="text-sm text-fg-muted">
                  {facts.docType}
                  {showDepartment ? <DepartmentText>{facts.department}</DepartmentText> : null}
                </p>
                <AssignmentLine row={row} />
              </div>
            </div>
            {facts.counterparty || facts.gross ? (
              <div className="flex items-start justify-between gap-4 pl-8">
                <div className="min-w-0">
                  {facts.counterparty ? (
                    <p className="wrap-break-word">
                      <WithRole value={facts.counterparty} />
                    </p>
                  ) : null}
                  {facts.number ? (
                    <p className="text-sm wrap-anywhere text-fg-muted">
                      <WithRole value={facts.number} />
                    </p>
                  ) : null}
                </div>
                {facts.gross ? <p className="font-semibold whitespace-nowrap tabular-nums">{facts.gross}</p> : null}
              </div>
            ) : null}
            <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 pl-8">
              <StatusBadge status={row.status} />
              <span className="text-sm text-fg-muted">{t('list.receivedAt', { date: facts.received })}</span>
            </div>
          </li>
        );
      })}
    </ul>
  );
}

/**
 * Who handles a review and by when, under the type. Only while the review is pending: after
 * the decision the assignment is history (the detail view keeps it).
 */
function AssignmentLine({ row }: { row: Row }) {
  const { t } = useTranslation('inbox');
  const assignment = row.reviewAssignment;
  if (row.status !== 'NEEDS_REVIEW' && row.status !== 'FAILED') return null;
  if (!assignment?.assignee && !assignment?.dueOn) return null;
  return (
    <p className="flex flex-wrap gap-x-2 text-sm text-fg-muted">
      {assignment.assignee ? <span>{t('list.assignee', { name: assignment.assignee.displayName })}</span> : null}
      {assignment.dueOn ? (
        <span className={cn(assignment.overdue && 'font-medium text-danger')}>
          {t('list.dueOn', { date: formatDate(assignment.dueOn, currentLanguage()) })}
          {assignment.overdue ? ` · ${t('list.overdue')}` : ''}
        </span>
      ) : null}
    </p>
  );
}

/** The department after the type: "Invoice · Accounting". */
function DepartmentText({ children }: { children: string }) {
  return (
    <>
      <span aria-hidden="true"> · </span>
      <span className="sr-only">, </span>
      {children}
    </>
  );
}

/** Placeholders in the shape of the table or the cards while the first page loads. */
export function ListSkeleton({ wide }: { wide: boolean }) {
  if (!wide) {
    return (
      <div className="flex flex-col gap-3">
        {[0, 1, 2].map((index) => (
          <div key={index} className="flex flex-col gap-3 rounded-lg border border-border bg-surface p-4">
            <Skeleton className="h-5 w-3/4" />
            <Skeleton className="h-6 w-32" />
            <Skeleton className="h-5 w-full" />
          </div>
        ))}
      </div>
    );
  }
  return (
    <div className="rounded-lg border border-border bg-surface">
      <div className="h-11 border-b border-border bg-surface-muted" />
      {[0, 1, 2, 3, 4].map((index) => (
        <div key={index} className="flex items-center gap-6 border-b border-border px-4 py-4 last:border-b-0">
          <Skeleton className="h-5 flex-[3]" />
          <Skeleton className="h-6 flex-[1.5]" />
          <Skeleton className="h-5 flex-[2]" />
          <Skeleton className="h-5 flex-1" />
          <Skeleton className="h-5 flex-[1.5]" />
        </div>
      ))}
    </div>
  );
}
