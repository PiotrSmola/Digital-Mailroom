import { QueryClient } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { BATCH_MS, cachedDocumentVersions, createLiveInvalidator, isDocumentRemoved, isNewerThan, STATS_INTERVAL_MS } from './liveUpdates';
import { queryKeys } from './queryKeys';
import type { DocumentEvent } from './types';

const ID = '0b8c4aff-1755-571b-afbf-a413d22621a7';
const at = '2026-11-23T09:41:07.172Z';

function setup() {
  const queryClient = new QueryClient();
  queryClient.setQueryData(queryKeys.documents.list({ page: 1 }), { nodes: [] });
  queryClient.setQueryData(queryKeys.documents.navCounts, {});
  queryClient.setQueryData(queryKeys.documents.detail(ID), { document: { id: ID, version: 5, assignmentVersion: 2 } });
  queryClient.setQueryData(queryKeys.documents.reviewHistory(ID), { pages: [] });
  queryClient.setQueryData(queryKeys.failed.list({}), { nodes: [] });
  queryClient.setQueryData(queryKeys.stats.range({ from: '2026-11-01', to: '2026-11-23' }), {});
  queryClient.setQueryData(queryKeys.me, { id: 'u' });
  const invalidator = createLiveInvalidator(queryClient);
  const stale = (key: readonly unknown[]) => queryClient.getQueryState(key)?.isInvalidated ?? false;
  return { queryClient, invalidator, stale };
}

const changed = (version: number, assignmentVersion = 1): DocumentEvent => ({
  type: 'document.status_changed',
  id: ID,
  status: 'APPROVED',
  department: 'accounting',
  at,
  version,
  assignmentVersion,
});

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe('live invalidation', () => {
  it('document.created invalidates the lists and failedDocuments after the batch window', () => {
    const { invalidator, stale } = setup();
    invalidator.handleEvent({ type: 'document.created', id: 'new', status: 'RECEIVED', department: null, at, version: 1, assignmentVersion: 1 });

    expect(stale(queryKeys.documents.list({ page: 1 }))).toBe(false);
    vi.advanceTimersByTime(BATCH_MS);

    expect(stale(queryKeys.documents.list({ page: 1 }))).toBe(true);
    expect(stale(queryKeys.documents.navCounts)).toBe(true);
    expect(stale(queryKeys.failed.list({}))).toBe(true);
    expect(stale(queryKeys.documents.detail(ID))).toBe(false);
    expect(stale(queryKeys.me)).toBe(false);
  });

  it('a status change the detail already has still refreshes the journal and the lists', () => {
    const { invalidator, stale } = setup();
    invalidator.handleEvent(changed(5));
    invalidator.handleEvent(changed(4));
    vi.advanceTimersByTime(STATS_INTERVAL_MS);

    expect(stale(queryKeys.documents.detail(ID))).toBe(false);
    expect(stale(queryKeys.documents.reviewHistory(ID))).toBe(true);
    // The lists may be older than the detail (fetched before it).
    expect(stale(queryKeys.documents.list({ page: 1 }))).toBe(true);
    expect(stale(queryKeys.failed.list({}))).toBe(true);
  });

  it('refreshes the document and the lists on a newer version', () => {
    const { invalidator, stale } = setup();
    invalidator.handleEvent(changed(6));
    vi.advanceTimersByTime(BATCH_MS);

    expect(stale(queryKeys.documents.detail(ID))).toBe(true);
    expect(stale(queryKeys.documents.list({ page: 1 }))).toBe(true);
  });

  it('batches a burst: each query is invalidated once', () => {
    const { queryClient, invalidator } = setup();
    const spy = vi.spyOn(queryClient, 'invalidateQueries');
    for (let i = 0; i < 10; i++) {
      invalidator.handleEvent({ type: 'document.created', id: `n${String(i)}`, status: 'RECEIVED', department: null, at, version: 1, assignmentVersion: 1 });
    }
    vi.advanceTimersByTime(BATCH_MS);

    const keys = spy.mock.calls.map(([filters]) => JSON.stringify(filters?.queryKey));
    expect(keys.filter((key) => key === JSON.stringify(queryKeys.documents.lists))).toHaveLength(1);
  });

  it('refetches statistics at most every 10 s', () => {
    const { queryClient, invalidator } = setup();
    const spy = vi.spyOn(queryClient, 'invalidateQueries');
    const statsCalls = () => spy.mock.calls.filter(([filters]) => filters?.queryKey?.[0] === 'stats').length;

    invalidator.handleEvent(changed(6));
    vi.advanceTimersByTime(BATCH_MS);
    expect(statsCalls()).toBe(1);

    invalidator.handleEvent(changed(7));
    invalidator.handleEvent(changed(8));
    vi.advanceTimersByTime(STATS_INTERVAL_MS / 2);
    expect(statsCalls()).toBe(1);
    vi.advanceTimersByTime(STATS_INTERVAL_MS);
    expect(statsCalls()).toBe(2);
  });

  it('document.removed drops the cached document, marks it removed and refreshes the lists', () => {
    const { queryClient, invalidator, stale } = setup();
    invalidator.handleEvent({ type: 'document.removed', id: ID, at, version: 6, assignmentVersion: 1 });
    vi.advanceTimersByTime(BATCH_MS);

    expect(queryClient.getQueryData(queryKeys.documents.detail(ID))).toBeUndefined();
    expect(queryClient.getQueryData(queryKeys.documents.reviewHistory(ID))).toBeUndefined();
    expect(isDocumentRemoved(ID)).toBe(true);
    expect(stale(queryKeys.documents.list({ page: 1 }))).toBe(true);
  });

  it.each([false, true])('every hello refetches all document data at once, not the session (reconnect: %s)', (reconnect) => {
    const { invalidator, stale } = setup();
    invalidator.handleHello({ reconnect });
    expect(stale(queryKeys.documents.detail(ID))).toBe(true);
    expect(stale(queryKeys.documents.list({ page: 1 }))).toBe(true);
    expect(stale(queryKeys.me)).toBe(false);
  });

  it('a hello after the server closed for a user change refetches the session too', () => {
    const { invalidator, stale } = setup();
    invalidator.handleHello({ reconnect: true, userChanged: true });
    expect(stale(queryKeys.me)).toBe(true);
  });

  it('reads the cached versions from the GraphQL result shape', () => {
    const { queryClient } = setup();
    expect(cachedDocumentVersions(queryClient, ID)).toEqual({ version: 5, assignmentVersion: 2 });
    queryClient.setQueryData(queryKeys.documents.detail(ID), { document: { id: ID, version: 4 } });
    expect(cachedDocumentVersions(queryClient, ID)).toEqual({ version: 4, assignmentVersion: 0 });
    queryClient.setQueryData(queryKeys.documents.detail(ID), { document: null });
    expect(cachedDocumentVersions(queryClient, ID)).toBeUndefined();
    expect(cachedDocumentVersions(queryClient, 'other')).toBeUndefined();
  });

  it('compares (version, assignmentVersion) as a pair (events.md)', () => {
    const cached = { version: 5, assignmentVersion: 2 };
    expect(isNewerThan({ version: 6, assignmentVersion: 1 }, cached)).toBe(true);
    expect(isNewerThan({ version: 5, assignmentVersion: 3 }, cached)).toBe(true);
    expect(isNewerThan({ version: 5, assignmentVersion: 2 }, cached)).toBe(false);
    expect(isNewerThan({ version: 4, assignmentVersion: 9 }, cached)).toBe(false);
  });

  it('refetches the detail and its journal on an assignment-only change (same version, newer assignment)', () => {
    const { invalidator, stale } = setup();
    invalidator.handleEvent(changed(5, 3));
    vi.advanceTimersByTime(BATCH_MS);
    expect(stale(queryKeys.documents.detail(ID))).toBe(true);
    expect(stale(queryKeys.documents.reviewHistory(ID))).toBe(true);
  });

  it('skips the detail for an event with the same pair it already shows', () => {
    const { invalidator, stale } = setup();
    invalidator.handleEvent(changed(5, 2));
    vi.advanceTimersByTime(BATCH_MS);
    expect(stale(queryKeys.documents.detail(ID))).toBe(false);
  });
});
