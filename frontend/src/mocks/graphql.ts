// GraphQL of the mock: every request is executed with graphql-js against the contract's
// schema.graphql, so a panel query that does not match the schema fails here exactly as
// it would against the backend. Resolvers read the in-memory documents (db.ts) and
// apply the reviewer scope, filters, ordering and cursor paging of the contract.
import {
  buildSchema,
  graphql,
  GraphQLError,
  type ExecutionResult,
  type GraphQLSchema,
} from 'graphql';

import { DOCUMENT_STATUSES, type DocumentOrder } from '../api/enums';
import type { DocumentFilter, PageInput, Stats } from '../api/generated/schema';
import type { User } from '../api/types';
import schemaSource from '@contract/schema.graphql?raw';
import type { MockDb } from './db';
import { fixtureStats, type DocumentRecord } from './fixtures';
import { canSee, projectFor } from './scope';

let schema: GraphQLSchema | undefined;

export function contractSchema(): GraphQLSchema {
  schema ??= buildSchema(schemaSource);
  return schema;
}

function requestError(code: string, message: string): GraphQLError {
  return new GraphQLError(message, { extensions: { code } });
}

const DEFAULT_PAGE_SIZE = 25;
const MAX_PAGE_SIZE = 100;
const MAX_SEARCH_LENGTH = 200;

function normaliseNip(value: string): string | null {
  const digits = value.replace(/^\s*PL/i, '').replace(/[\s-]/g, '');
  return /^\d{10}$/.test(digits) ? digits : null;
}

function matchesSearch(document: DocumentRecord, search: string): boolean {
  const nip = normaliseNip(search);
  if (nip && document.summary?.counterpartyNip === nip) return true;
  const needle = search.toLowerCase();
  return [document.file.filename, document.summary?.reference, document.summary?.counterpartyName].some(
    (value) => value?.toLowerCase().includes(needle),
  );
}

function applyFilter(documents: DocumentRecord[], filter: DocumentFilter | null | undefined, withStatus: boolean, user: User) {
  if (!filter) return documents;
  const search = filter.search?.trim() ?? '';
  if (search.length > MAX_SEARCH_LENGTH) {
    throw requestError('invalid_request', 'search is longer than 200 characters');
  }
  return documents.filter((document) => {
    if (withStatus && filter.status?.length && !filter.status.includes(document.status)) return false;
    if (filter.docType?.length && !(document.docType && filter.docType.includes(document.docType))) return false;
    if (filter.department?.length && !(document.department && filter.department.includes(document.department))) {
      return false;
    }
    if (filter.receivedFrom && document.referenceDate < filter.receivedFrom) return false;
    if (filter.receivedTo && document.referenceDate > filter.receivedTo) return false;
    if (filter.assignedToMe && (!document.reviewAssignment?.assigneeOptions || document.reviewAssignment.assignee?.id !== user.id)) return false;
    if (filter.reviewOverdue && !document.reviewAssignment?.overdue) return false;
    if (search && !matchesSearch(document, search)) return false;
    return true;
  });
}

function compareBy(order: DocumentOrder) {
  return (a: DocumentRecord, b: DocumentRecord): number => {
    const [left, right] =
      order === 'received_at_asc'
        ? [a.receivedAt, b.receivedAt]
        : order === 'updated_at_desc'
          ? [b.updatedAt, a.updatedAt]
          : [b.receivedAt, a.receivedAt];
    if (left !== right) return left < right ? -1 : 1;
    return a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
  };
}

interface Cursor {
  offset: number;
  query: string;
}

function encodeCursor(cursor: Cursor): string {
  return btoa(JSON.stringify(cursor));
}

function decodeCursor(value: string, query: string): number {
  try {
    const cursor = JSON.parse(atob(value)) as Partial<Cursor>;
    if (cursor.query === query && typeof cursor.offset === 'number' && cursor.offset >= 0) return cursor.offset;
  } catch {
    // falls through to invalid_cursor
  }
  throw requestError('invalid_cursor', 'the cursor does not belong to this query');
}

function connection(sorted: DocumentRecord[], countsFrom: DocumentRecord[], page: PageInput | null | undefined, query: string) {
  const first = page?.first ?? DEFAULT_PAGE_SIZE;
  if (!Number.isInteger(first) || first < 1 || first > MAX_PAGE_SIZE) {
    throw new GraphQLError('first must be 1..100', {
      extensions: { code: 'invalid_request', details: { errors: [{ path: 'page.first', type: 'less_than_equal' }] } },
    });
  }
  const offset = page?.after ? decodeCursor(page.after, query) + 1 : 0;
  const nodes = sorted.slice(offset, offset + first);
  const last = offset + nodes.length - 1;
  return {
    nodes,
    totalCount: sorted.length,
    pageInfo: {
      hasNextPage: last + 1 < sorted.length,
      endCursor: nodes.length ? encodeCursor({ offset: last, query }) : null,
    },
    statusCounts: DOCUMENT_STATUSES.map((status) => ({
      status,
      count: countsFrom.filter((document) => document.status === status).length,
    })),
  };
}

const DAY_MS = 86_400_000;

function daysBetween(from: string, to: string): number {
  return Math.round((Date.parse(`${to}T00:00:00Z`) - Date.parse(`${from}T00:00:00Z`)) / DAY_MS);
}

/**
 * Statistics for `range`: the fixture's days where they overlap, zeros elsewhere. `share`
 * (0..1) scales every count down for a reviewer: the fixture is the organisation's, and the
 * mock has no history per department, so a reviewer gets the share of the fixture
 * documents they may see (an approximation; the contract limits `stats` to the scope).
 */
export function statsFor(from: string, to: string, share = 1): Stats {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(from) || !/^\d{4}-\d{2}-\d{2}$/.test(to)) {
    throw requestError('invalid_request', 'dates must be YYYY-MM-DD');
  }
  if (from > to || daysBetween(from, to) > 366) {
    throw requestError('invalid_date_range', 'from is after to, or the range exceeds 366 days');
  }
  const fixture = fixtureStats();
  if (share === 1 && fixture.range.from === from && fixture.range.to === to) return fixture;
  const byDay = new Map(fixture.throughput.map((day) => [day.date, day]));
  const part = (value: number) => Math.round(value * share);
  const throughput = Array.from({ length: daysBetween(from, to) + 1 }, (_, index) => {
    const date = new Date(Date.parse(`${from}T00:00:00Z`) + index * DAY_MS).toISOString().slice(0, 10);
    const day = byDay.get(date);
    return day
      ? { date, received: part(day.received), approved: part(day.approved), rejected: part(day.rejected), failed: part(day.failed) }
      : { date, received: 0, approved: 0, rejected: 0, failed: 0 };
  });
  const received = throughput.reduce((sum, day) => sum + day.received, 0);
  const ratio = fixture.received ? received / fixture.received : 0;
  const scale = (value: number) => Math.round(value * ratio);
  return {
    range: { from, to },
    received,
    throughput,
    stageDurations: fixture.stageDurations.map((entry) => {
      const runs = scale(entry.runs);
      return { stage: entry.stage, runs, meanMs: runs ? (entry.meanMs ?? null) : null };
    }),
    failureRate: { count: throughput.reduce((sum, day) => sum + day.failed, 0), total: received },
    manualReviewRate: {
      count: Math.min(scale(fixture.manualReviewRate.count), received),
      total: Math.min(scale(fixture.manualReviewRate.total), received),
    },
    // A mean does not scale: the fixture's, or null when nothing in the range was decided.
    meanTimeToDecisionMs: throughput.some((day) => day.approved + day.rejected > 0) ? (fixture.meanTimeToDecisionMs ?? null) : null,
  };
}

interface Context {
  user: User;
}

function rootValue(db: MockDb) {
  const visible = (user: User) =>
    db
      .all()
      .filter((document) => canSee(user, document))
      .map((document) => projectFor(user, document, db.now()));

  return {
    me: (_args: unknown, { user }: Context) => user,
    documents: (
      args: { filter?: DocumentFilter | null; page?: PageInput | null; order?: DocumentOrder | null },
      { user }: Context,
    ) => {
      const order = args.order ?? 'received_at_desc';
      const all = visible(user);
      const filtered = applyFilter(all, args.filter, true, user);
      const countsFrom = applyFilter(all, args.filter, false, user);
      const query = JSON.stringify({ filter: args.filter ?? null, order });
      return connection([...filtered].sort(compareBy(order)), countsFrom, args.page, query);
    },
    document: ({ id }: { id: string }, { user }: Context) => {
      const document = db.find(id);
      return document && canSee(user, document) ? projectFor(user, document, db.now()) : null;
    },
    reviewHistory: ({ documentId, beforeSequence }: { documentId: string; beforeSequence?: number | null }, { user }: Context) =>
      db.reviewHistory(user, documentId, beforeSequence),
    failedDocuments: ({ page }: { page?: PageInput | null }, { user }: Context) => {
      const failed = visible(user)
        .filter((document) => document.status === 'FAILED')
        .sort((a, b) => {
          const left = a.failure?.at ?? '';
          const right = b.failure?.at ?? '';
          return left === right ? (a.id < b.id ? -1 : 1) : left < right ? 1 : -1;
        });
      return connection(failed, failed, page, 'failedDocuments');
    },
    stats: ({ range }: { range: { from: string; to: string } }, { user }: Context) => {
      const all = db.all();
      const share = user.role === 'admin' || all.length === 0 ? 1 : all.filter((document) => canSee(user, document)).length / all.length;
      return statsFor(range.from, range.to, share);
    },
  };
}

export interface GraphqlRequestBody {
  query?: unknown;
  variables?: unknown;
  operationName?: unknown;
}

/** Executes one GraphQL request for `user` against the contract schema. */
export async function executeGraphql(db: MockDb, user: User, body: GraphqlRequestBody): Promise<ExecutionResult> {
  if (typeof body.query !== 'string') {
    return { errors: [requestError('invalid_request', 'query is required')] };
  }
  return graphql({
    schema: contractSchema(),
    source: body.query,
    variableValues: (body.variables ?? undefined) as Record<string, unknown> | undefined,
    operationName: typeof body.operationName === 'string' ? body.operationName : undefined,
    rootValue: rootValue(db),
    contextValue: { user } satisfies Context,
  });
}
