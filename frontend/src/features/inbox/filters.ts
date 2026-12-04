// The inbox filter as it lives in the URL (`?status=needs_review&type=invoice&q=...`),
// parsed defensively (anything unknown is ignored), and turned into the GraphQL
// variables of `documents(filter, page, order)`.
import {
  DEPARTMENTS,
  DOC_TYPES,
  DOCUMENT_ORDERS,
  PROCESSING_STATUSES,
  type Department,
  type DocType,
  type DocumentOrder,
  type DocumentStatus,
} from '../../api/enums';
import type { DocumentFilter } from '../../api/generated/schema';

/** Rows per page. */
export const PAGE_SIZE = 25;
/** The contract's limit on `filter.search`. */
export const SEARCH_MAX_LENGTH = 200;
export const DEFAULT_ORDER: DocumentOrder = 'received_at_desc';

/**
 * The status tabs, in the order a reviewer looks at them. The four pipeline statuses a
 * document passes on its own are one tab ("being processed"), and an exported document
 * is an approved one that has also been handed on, so they share the "approved" tab.
 */
export const STATUS_GROUPS = {
  needs_review: ['NEEDS_REVIEW'],
  processing: [...PROCESSING_STATUSES],
  approved: ['APPROVED', 'EXPORTED'],
  rejected: ['REJECTED'],
  failed: ['FAILED'],
} as const satisfies Record<string, readonly DocumentStatus[]>;

export type StatusGroup = keyof typeof STATUS_GROUPS;
export const STATUS_GROUP_KEYS = Object.keys(STATUS_GROUPS) as StatusGroup[];

/**
 * The tabs that can hold a pending review (README, "Review assignments": NEEDS_REVIEW, and
 * an invoice whose export the receiver refused, which is FAILED). "My reviews" and
 * "overdue" match pending reviews only, so the other tabs are empty with them.
 */
export const PENDING_GROUPS: readonly StatusGroup[] = ['needs_review', 'failed'];

/** Whether a filter on pending reviews is on ("my reviews", "overdue"). */
export function reviewFilterOn(filters: Pick<InboxFilters, 'assignedToMe' | 'reviewOverdue'>): boolean {
  return filters.assignedToMe || filters.reviewOverdue;
}

export interface InboxFilters {
  status: StatusGroup | null;
  docType: DocType | null;
  department: Department | null;
  search: string;
  /** `YYYY-MM-DD` or empty. */
  from: string;
  to: string;
  order: DocumentOrder;
  assignedToMe: boolean;
  reviewOverdue: boolean;
}

export const EMPTY_FILTERS: InboxFilters = {
  status: null,
  docType: null,
  department: null,
  search: '',
  from: '',
  to: '',
  order: DEFAULT_ORDER,
  assignedToMe: false,
  reviewOverdue: false,
};

/** URL parameter of each filter. */
export const PARAM = {
  status: 'status',
  docType: 'type',
  department: 'department',
  search: 'q',
  from: 'from',
  to: 'to',
  order: 'sort',
  assignedToMe: 'mine',
  reviewOverdue: 'overdue',
} as const satisfies Record<keyof InboxFilters, string>;

function oneOf<T extends string>(values: readonly T[], value: string | null): T | null {
  return value !== null && (values as readonly string[]).includes(value) ? (value as T) : null;
}

/** A real calendar day as `YYYY-MM-DD`, or empty. */
export function validDate(value: string | null): string {
  if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return '';
  const date = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(date.getTime()) && date.toISOString().startsWith(value) ? value : '';
}

export function parseFilters(params: URLSearchParams): InboxFilters {
  return {
    status: oneOf(STATUS_GROUP_KEYS, params.get(PARAM.status)),
    docType: oneOf(DOC_TYPES, params.get(PARAM.docType)),
    department: oneOf(DEPARTMENTS, params.get(PARAM.department)),
    search: (params.get(PARAM.search) ?? '').slice(0, SEARCH_MAX_LENGTH),
    from: validDate(params.get(PARAM.from)),
    to: validDate(params.get(PARAM.to)),
    order: oneOf(DOCUMENT_ORDERS, params.get(PARAM.order)) ?? DEFAULT_ORDER,
    assignedToMe: params.get(PARAM.assignedToMe) === '1',
    reviewOverdue: params.get(PARAM.reviewOverdue) === '1',
  };
}

/**
 * Writes the filters into `params` (other parameters are kept). Defaults are left out,
 * so the plain inbox stays at `/`.
 */
export function writeFilters(params: URLSearchParams, filters: InboxFilters): URLSearchParams {
  const next = new URLSearchParams(params);
  const values: Record<keyof InboxFilters, string | null> = {
    status: filters.status,
    docType: filters.docType,
    department: filters.department,
    search: filters.search.trim() ? filters.search : null,
    from: filters.from || null,
    to: filters.to || null,
    order: filters.order === DEFAULT_ORDER ? null : filters.order,
    assignedToMe: filters.assignedToMe ? '1' : null,
    reviewOverdue: filters.reviewOverdue ? '1' : null,
  };
  for (const [key, value] of Object.entries(values) as [keyof InboxFilters, string | null][]) {
    if (value === null) next.delete(PARAM[key]);
    else next.set(PARAM[key], value);
  }
  return next;
}

/** The received-date range is backwards (the server would answer nothing useful). */
export function dateRangeInvalid(filters: Pick<InboxFilters, 'from' | 'to'>): boolean {
  return Boolean(filters.from && filters.to && filters.from > filters.to);
}

/** Whether anything but the order narrows the list (for "clear filters"). */
export function hasActiveFilters(filters: InboxFilters): boolean {
  return [filters.status, filters.docType, filters.department, filters.search.trim(), filters.from, filters.to, filters.assignedToMe, filters.reviewOverdue].some(Boolean);
}

/** `DocumentFilter` for GraphQL; a backwards date range is not sent. */
export function toDocumentFilter(filters: InboxFilters): DocumentFilter {
  const filter: DocumentFilter = {};
  if (filters.status) filter.status = [...STATUS_GROUPS[filters.status]];
  if (filters.docType) filter.docType = [filters.docType];
  if (filters.department) filter.department = [filters.department];
  if (filters.assignedToMe) filter.assignedToMe = true;
  if (filters.reviewOverdue) filter.reviewOverdue = true;
  const search = filters.search.trim();
  if (search) filter.search = search;
  if (!dateRangeInvalid(filters)) {
    if (filters.from) filter.receivedFrom = filters.from;
    if (filters.to) filter.receivedTo = filters.to;
  }
  return filter;
}

/** Count of a status tab from `statusCounts` (null for "all": the sum). */
export function groupCount(counts: readonly { status: DocumentStatus; count: number }[], group: StatusGroup | null): number {
  const statuses: readonly DocumentStatus[] | null = group ? STATUS_GROUPS[group] : null;
  return counts.reduce((sum, entry) => (statuses === null || statuses.includes(entry.status) ? sum + entry.count : sum), 0);
}
