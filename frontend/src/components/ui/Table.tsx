// Table primitives: a real <table> (headers announced with each cell), a scroll
// container for narrow screens, and sortable column headers.
import { ArrowDown, ArrowUp, ArrowUpDown } from 'lucide-react';
import type { ComponentPropsWithRef, ReactNode } from 'react';
import { useTranslation } from 'react-i18next';

import { cn } from './cn';

interface TableScrollerProps {
  /** Names the scroll region (usually the id of the heading above the table). */
  labelledBy: string;
  children: ReactNode;
  className?: string;
}

/**
 * The frame around a table. When the table is wider than the screen it scrolls sideways;
 * the region is focusable so keyboard users can scroll it too.
 */
export function TableScroller({ labelledBy, children, className }: TableScrollerProps) {
  return (
    <div
      role="region"
      aria-labelledby={labelledBy}
      // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- a scrollable region must be reachable by keyboard (WCAG 2.1.1)
      tabIndex={0}
      className={cn('overflow-x-auto rounded-lg border border-border bg-surface', className)}
    >
      {children}
    </div>
  );
}

export function Table({ className, ...props }: ComponentPropsWithRef<'table'>) {
  return <table className={cn('w-full border-collapse text-left text-[0.9375rem]', className)} {...props} />;
}

export function TableHead({ className, ...props }: ComponentPropsWithRef<'thead'>) {
  return <thead className={cn('border-b border-border bg-surface-muted', className)} {...props} />;
}

export function TableBody({ className, ...props }: ComponentPropsWithRef<'tbody'>) {
  return <tbody className={cn('divide-y divide-border', className)} {...props} />;
}

export function TableRow({ className, ...props }: ComponentPropsWithRef<'tr'>) {
  return <tr className={cn('align-middle', className)} {...props} />;
}

export function TableHeaderCell({ className, scope = 'col', ...props }: ComponentPropsWithRef<'th'>) {
  return (
    <th
      scope={scope}
      className={cn('px-4 py-2.5 text-sm font-semibold whitespace-nowrap text-fg-muted', className)}
      {...props}
    />
  );
}

export function TableCell({ className, ...props }: ComponentPropsWithRef<'td'>) {
  return <td className={cn('px-4 py-3 text-fg', className)} {...props} />;
}

export type SortDirection = 'ascending' | 'descending';

interface SortableHeaderCellProps extends Omit<ComponentPropsWithRef<'th'>, 'onClick'> {
  /** The column's visible name. */
  label: string;
  /** This column's direction when the table is sorted by it, otherwise null. */
  direction: SortDirection | null;
  onSort: () => void;
}

/**
 * A column header that sorts. `aria-sort` on the header tells screen readers the current
 * order; the button inside says what activating it does.
 */
export function SortableHeaderCell({ label, direction, onSort, className, ...props }: SortableHeaderCellProps) {
  const { t } = useTranslation();
  const Icon = direction === 'ascending' ? ArrowUp : direction === 'descending' ? ArrowDown : ArrowUpDown;
  return (
    <TableHeaderCell aria-sort={direction ?? 'none'} className={cn('p-0', className)} {...props}>
      <button
        type="button"
        onClick={onSort}
        title={t('table.sortBy', { column: label })}
        className={cn(
          'inline-flex min-h-11 w-full items-center gap-1.5 px-4 text-left font-semibold',
          direction ? 'text-fg' : 'text-fg-muted hover:text-fg',
        )}
      >
        {label}
        <Icon aria-hidden="true" className={cn('size-4 shrink-0', !direction && 'opacity-60')} />
      </button>
    </TableHeaderCell>
  );
}
