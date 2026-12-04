// The filters above the list: status tabs with counts, search, sort and the secondary
// filters (type, department for admins, received dates). Their state is the URL.
import { Check, Search, SlidersHorizontal, X } from 'lucide-react';
import { useEffect, useId, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';

import { DEPARTMENTS, DOC_TYPES, DOCUMENT_ORDERS, type DocumentStatus } from '../../api/enums';
import { Button } from '../../components/ui/Button';
import { cn } from '../../components/ui/cn';
import { Field, Input, SelectField, TextField } from '../../components/ui/Field';
import { useEnumLabel } from '../../lib/codes';
import { formatCount } from '../../lib/format';
import { currentLanguage } from '../../lib/i18n';
import {
  dateRangeInvalid,
  EMPTY_FILTERS,
  groupCount,
  hasActiveFilters,
  SEARCH_MAX_LENGTH,
  PENDING_GROUPS,
  STATUS_GROUP_KEYS,
  type InboxFilters,
  type StatusGroup,
} from './filters';

type UpdateFilters = (patch: Partial<InboxFilters>, options?: { replace?: boolean }) => void;

/** Wait after the last keystroke before the search goes into the URL (and the query). */
export const SEARCH_DEBOUNCE_MS = 300;

interface StatusTabsProps {
  value: StatusGroup | null;
  /** `statusCounts` of the current data; null while the first page loads. */
  counts: readonly { status: DocumentStatus; count: number }[] | null;
  onChange: (value: StatusGroup | null) => void;
  /**
   * Only pending reviews can match ("my reviews", "overdue" are on): the tabs of statuses
   * that can never hold one are disabled (their counts are 0 anyway).
   */
  pendingOnly?: boolean;
}

/**
 * The status filter as a row of toggle buttons (one pressed). The counts come from
 * `statusCounts`, which ignore the status part of the filter, so every tab says how many
 * documents it would show. Waiting for a person and failures get their tone when non-zero.
 */
export function StatusTabs({ value, counts, onChange, pendingOnly = false }: StatusTabsProps) {
  const { t } = useTranslation('inbox');
  const language = currentLanguage();
  const tabs: { key: StatusGroup | null; text: string }[] = [
    { key: null, text: t('filters.tabs.all') },
    ...STATUS_GROUP_KEYS.map((key) => ({ key, text: t(`filters.tabs.${key}`) })),
  ];

  return (
    <div
      role="group"
      aria-label={t('filters.statusLabel')}
      className="relative -mx-4 flex gap-1 overflow-x-auto border-b border-border px-4 sm:mx-0 sm:px-0"
    >
      {tabs.map(({ key, text }) => {
        const selected = key === value;
        const disabled = pendingOnly && key !== null && !PENDING_GROUPS.includes(key);
        const count = counts ? groupCount(counts, key) : null;
        const tone =
          count && key === 'needs_review'
            ? 'border-warning-border bg-warning-subtle text-warning'
            : count && key === 'failed'
              ? 'border-danger-border bg-danger-subtle text-danger'
              : selected
                ? 'border-transparent bg-accent-subtle text-accent'
                : 'border-transparent bg-surface-muted text-fg-muted';
        return (
          <button
            key={key ?? 'all'}
            type="button"
            aria-pressed={selected}
            disabled={disabled}
            onClick={() => {
              if (!selected) onChange(key);
            }}
            className={cn(
              // `relative`: the visually hidden count stays inside the scrolling strip
              // (an absolutely positioned sr-only span would widen the page otherwise).
              'relative -mb-px inline-flex min-h-11 shrink-0 items-center gap-2 border-b-2 px-2.5 text-[0.9375rem] whitespace-nowrap',
              'disabled:cursor-not-allowed disabled:opacity-45',
              // Selected: accent text, a 2 px underline and bold weight (not colour alone).
              selected
                ? 'border-accent font-semibold text-accent forced-colors:border-[Highlight]'
                : 'border-transparent font-medium text-fg-muted enabled:hover:text-fg',
            )}
          >
            {text}
            {count !== null ? (
              <>
                <span aria-hidden="true" className={cn('rounded-full border px-2 text-xs leading-5 font-semibold tabular-nums', tone)}>
                  {formatCount(count, language)}
                </span>
                {/* The space is its own text node: a space at the start of the hidden
                    text would be trimmed from the accessible name ("All (14)"). */}
                {' '}
                <span className="sr-only">{t('filters.count', { count: formatCount(count, language) })}</span>
              </>
            ) : null}
          </button>
        );
      })}
    </div>
  );
}

interface SearchFieldProps {
  value: string;
  update: UpdateFilters;
}

/** Search as you type: the text goes into the URL after a short pause, or at once on Enter. */
function SearchField({ value, update }: SearchFieldProps) {
  const { t } = useTranslation('inbox');
  const hintId = useId();
  const [text, setText] = useState(value);
  // What this field last wrote to the URL; any other URL value (back/forward, "clear
  // filters") replaces the text.
  const [written, setWritten] = useState(value);
  const [seen, setSeen] = useState(value);
  if (value !== seen) {
    setSeen(value);
    if (value !== written) {
      setText(value);
      setWritten(value);
    }
  }

  useEffect(() => {
    if (text === value) return;
    const timer = setTimeout(() => {
      setWritten(text);
      update({ search: text }, { replace: true });
    }, SEARCH_DEBOUNCE_MS);
    return () => {
      clearTimeout(timer);
    };
  }, [text, value, update]);

  return (
    <form
      role="search"
      className="min-w-0 flex-1"
      onSubmit={(event) => {
        event.preventDefault();
        setWritten(text);
        update({ search: text }, { replace: true });
      }}
    >
      <Field label={t('filters.search')}>
        {(control) => (
          <span className="relative flex">
            <Search aria-hidden="true" className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-fg-muted" />
            <Input
              {...control}
              aria-describedby={hintId}
              type="search"
              value={text}
              maxLength={SEARCH_MAX_LENGTH}
              placeholder={t('filters.searchPlaceholder')}
              autoComplete="off"
              enterKeyHint="search"
              className="pl-10"
              onChange={(event) => {
                setText(event.target.value);
              }}
            />
          </span>
        )}
      </Field>
      <span id={hintId} className="sr-only">
        {t('filters.searchHint')}
      </span>
    </form>
  );
}

/**
 * A quick filter that is either on or off: a rounded chip, quiet when off, accent with a
 * check when on (`aria-pressed`, so the state is not colour alone).
 */
export function FilterChip({ pressed, onToggle, children }: { pressed: boolean; onToggle: () => void; children: ReactNode }) {
  return (
    <button
      type="button"
      aria-pressed={pressed}
      onClick={onToggle}
      className={cn(
        'inline-flex min-h-11 items-center gap-1.5 rounded-full border px-3.5 text-sm font-medium whitespace-nowrap sm:min-h-9',
        'transition-[background-color,border-color,color]',
        pressed
          ? 'border-accent bg-accent-subtle text-accent forced-colors:border-[Highlight]'
          : 'border-border-strong bg-surface text-fg-muted hover:bg-surface-muted hover:text-fg',
      )}
    >
      {pressed ? <Check aria-hidden="true" className="-ml-0.5 size-4 shrink-0" /> : null}
      {children}
    </button>
  );
}

/** Turning a review filter on keeps a status tab only when it can hold pending reviews. */
function pendingStatus(filters: InboxFilters): Partial<InboxFilters> {
  return filters.status && !PENDING_GROUPS.includes(filters.status) ? { status: null } : {};
}

interface FilterBarProps {
  filters: InboxFilters;
  update: UpdateFilters;
  /** Admins filter by department; a reviewer has one. */
  showDepartment: boolean;
}

export function FilterBar({ filters, update, showDepartment }: FilterBarProps) {
  const { t } = useTranslation('inbox');
  const label = useEnumLabel();
  const moreId = useId();
  const [moreOpen, setMoreOpen] = useState(false);
  const rangeInvalid = dateRangeInvalid(filters);
  const secondaryActive = [filters.docType, showDepartment ? filters.department : null, filters.from, filters.to].filter(Boolean).length;
  const active = hasActiveFilters(filters);

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-end gap-3">
        <SearchField value={filters.search} update={update} />
        <Button
          icon={SlidersHorizontal}
          aria-expanded={moreOpen}
          aria-controls={moreId}
          className="md:hidden"
          onClick={() => {
            setMoreOpen((open) => !open);
          }}
        >
          {secondaryActive ? t('filters.moreActive', { count: secondaryActive }) : t('filters.more')}
        </Button>
      </div>

      <div
        id={moreId}
        className={cn(
          // The order select is wider: its longest option must not be cut off.
          'grid gap-3 sm:grid-cols-2 md:grid-cols-[13.5rem_repeat(auto-fit,minmax(9rem,1fr))] md:items-start',
          !moreOpen && 'max-md:hidden',
        )}
      >
        <SelectField
          label={t('filters.sort')}
          value={filters.order}
          onChange={(event) => {
            update({ order: event.target.value as InboxFilters['order'] });
          }}
        >
          {DOCUMENT_ORDERS.map((order) => (
            <option key={order} value={order}>
              {label('DocumentOrder', order)}
            </option>
          ))}
        </SelectField>
        <SelectField
          label={t('filters.docType')}
          value={filters.docType ?? ''}
          onChange={(event) => {
            update({ docType: (event.target.value || null) as InboxFilters['docType'] });
          }}
        >
          <option value="">{t('filters.allTypes')}</option>
          {DOC_TYPES.map((type) => (
            <option key={type} value={type}>
              {label('DocType', type)}
            </option>
          ))}
        </SelectField>
        {showDepartment ? (
          <SelectField
            label={t('filters.department')}
            value={filters.department ?? ''}
            onChange={(event) => {
              update({ department: (event.target.value || null) as InboxFilters['department'] });
            }}
          >
            <option value="">{t('filters.allDepartments')}</option>
            {DEPARTMENTS.map((department) => (
              <option key={department} value={department}>
                {label('Department', department)}
              </option>
            ))}
          </SelectField>
        ) : null}
        <TextField
          label={t('filters.from')}
          type="date"
          value={filters.from}
          max={filters.to || undefined}
          onChange={(event) => {
            update({ from: event.target.value }, { replace: true });
          }}
        />
        <TextField
          label={t('filters.to')}
          type="date"
          value={filters.to}
          min={filters.from || undefined}
          error={rangeInvalid ? t('filters.rangeInvalid') : undefined}
          onChange={(event) => {
            update({ to: event.target.value }, { replace: true });
          }}
        />
      </div>

      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <div role="group" aria-label={t('filters.reviewLabel')} className="flex flex-wrap gap-2">
          <FilterChip
            pressed={filters.assignedToMe}
            onToggle={() => {
              update({ assignedToMe: !filters.assignedToMe, ...pendingStatus(filters) });
            }}
          >
            {t('filters.mine')}
          </FilterChip>
          <FilterChip
            pressed={filters.reviewOverdue}
            onToggle={() => {
              update({ reviewOverdue: !filters.reviewOverdue, ...pendingStatus(filters) });
            }}
          >
            {t('filters.overdue')}
          </FilterChip>
        </div>
        {active ? (
          <Button
            variant="ghost"
            icon={X}
            className="-mr-2 px-2"
            onClick={() => {
              update({ ...EMPTY_FILTERS, order: filters.order });
            }}
          >
            {t('filters.clear')}
          </Button>
        ) : null}
      </div>
    </div>
  );
}
