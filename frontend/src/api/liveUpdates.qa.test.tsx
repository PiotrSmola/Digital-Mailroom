/* eslint-disable @typescript-eslint/no-non-null-assertion -- QA tests index into known fixtures and use one-line callbacks */
// QA: live invalidation timing and rules (docs/api/events.md, "What the panel does with
// events"), plus one end-to-end pass: mock WebSocket -> LiveUpdates -> refetched counts.
import { QueryClient } from '@tanstack/react-query';
import { act, renderHook, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { RouteObject } from 'react-router';

import { RequireAuth } from '../auth/RequireAuth';
import { AppShell } from '../components/AppShell';
import { Page } from '../components/Page';
import { ACCOUNTING_REVIEWER, renderApp } from '../test/render';
import { mockDb } from '../test/server';
import { FIXTURE_NEEDS_REVIEW } from '../test/fixtureCounts';
import { approveDocument, reclassifyDocument } from './documents';
import {
  BATCH_MS,
  clearRemovedDocuments,
  createLiveInvalidator,
  isDocumentRemoved,
  markDocumentRemoved,
  STATS_INTERVAL_MS,
  useDocumentRemoved,
} from './liveUpdates';
import { queryKeys } from './queryKeys';
import type { DocumentEvent } from './types';

const ID = '0b8c4aff-1755-571b-afbf-a413d22621a7';
const OTHER = '7b929e10-06ee-5210-a735-6bea687998e3';
const at = '2026-11-23T09:41:07.172Z';

const changed = (id: string, version: number): DocumentEvent => ({ type: 'document.status_changed', id, status: 'APPROVED', department: 'accounting', at, version, assignmentVersion: 1 });

function setup() {
  const queryClient = new QueryClient();
  const detailData = { document: { id: ID, version: 5, assignmentVersion: 1 } };
  queryClient.setQueryData(queryKeys.documents.list({ page: 1 }), { nodes: [] });
  queryClient.setQueryData(queryKeys.documents.detail(ID), detailData);
  queryClient.setQueryData(queryKeys.documents.detail(OTHER), { document: { id: OTHER, version: 7, assignmentVersion: 1 } });
  queryClient.setQueryData(queryKeys.failed.list({}), { nodes: [] });
  queryClient.setQueryData(queryKeys.stats.range({ from: '2026-11-01', to: '2026-11-23' }), {});
  queryClient.setQueryData(queryKeys.me, { id: 'u' });
  const invalidator = createLiveInvalidator(queryClient);
  const spy = vi.spyOn(queryClient, 'invalidateQueries');
  const stale = (key: readonly unknown[]) => queryClient.getQueryState(key)?.isInvalidated ?? false;
  const statsCalls = () => spy.mock.calls.filter(([filters]) => filters?.queryKey?.[0] === 'stats').length;
  return { queryClient, invalidator, stale, spy, statsCalls, detailData };
}

describe('timing', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it('the batch window starts at the first event and is not extended by later ones', () => {
    const { invalidator, stale } = setup();
    invalidator.handleEvent(changed(ID, 6));
    vi.advanceTimersByTime(200);
    invalidator.handleEvent(changed(OTHER, 8));
    vi.advanceTimersByTime(BATCH_MS - 200 - 1);
    expect(stale(queryKeys.documents.detail(ID))).toBe(false);
    vi.advanceTimersByTime(1);

    expect(stale(queryKeys.documents.detail(ID))).toBe(true);
    expect(stale(queryKeys.documents.detail(OTHER))).toBe(true);
  });

  it('a burst for one document invalidates its detail once', () => {
    const { invalidator, spy } = setup();
    for (let version = 6; version < 16; version++) invalidator.handleEvent(changed(ID, version));
    vi.advanceTimersByTime(BATCH_MS);

    const details = spy.mock.calls.filter(([filters]) => JSON.stringify(filters?.queryKey) === JSON.stringify(queryKeys.documents.detail(ID)));
    expect(details).toHaveLength(1);
  });

  it('events in two windows give two refetches of the lists', () => {
    const { invalidator, spy } = setup();
    const listCalls = () => spy.mock.calls.filter(([filters]) => JSON.stringify(filters?.queryKey) === JSON.stringify(queryKeys.documents.lists)).length;
    invalidator.handleEvent(changed(ID, 6));
    vi.advanceTimersByTime(BATCH_MS);
    invalidator.handleEvent(changed(ID, 7));
    vi.advanceTimersByTime(BATCH_MS);
    expect(listCalls()).toBe(2);
  });

  it('statistics: first refetch with the first batch, then never more than one per 10 s', () => {
    const { invalidator, statsCalls } = setup();
    const times: number[] = [];
    const spyStats = () => {
      const count = statsCalls();
      if (count > times.length) times.push(Date.now());
    };
    const start = Date.now();
    // An event every second for a minute.
    for (let second = 0; second < 60; second++) {
      invalidator.handleEvent({ type: 'document.created', id: `n${String(second)}`, status: 'RECEIVED', department: null, at, version: 1, assignmentVersion: 1 });
      vi.advanceTimersByTime(1000);
      spyStats();
    }
    vi.advanceTimersByTime(STATS_INTERVAL_MS);
    spyStats();

    const gaps = times.slice(1).map((time, index) => time - (times[index] ?? 0));
    expect(times[0]! - start).toBeLessThanOrEqual(BATCH_MS + 1000);
    expect(statsCalls()).toBeLessThanOrEqual(8);
    for (const gap of gaps) expect(gap).toBeGreaterThanOrEqual(STATS_INTERVAL_MS - 1000);
  });

  it('a quiet period lets the next statistics refetch go out with the batch again', () => {
    const { invalidator, statsCalls } = setup();
    invalidator.handleEvent(changed(ID, 6));
    vi.advanceTimersByTime(BATCH_MS);
    expect(statsCalls()).toBe(1);
    vi.advanceTimersByTime(STATS_INTERVAL_MS * 3);
    invalidator.handleEvent(changed(ID, 7));
    vi.advanceTimersByTime(BATCH_MS);
    expect(statsCalls()).toBe(2);
  });

  it('dispose() cancels what is pending: nothing is invalidated afterwards', () => {
    const { invalidator, spy } = setup();
    invalidator.handleEvent(changed(ID, 6));
    invalidator.dispose();
    vi.advanceTimersByTime(STATS_INTERVAL_MS * 2);
    expect(spy).not.toHaveBeenCalled();
  });

  it('flush() runs the pending invalidations at once and only once', () => {
    const { invalidator, stale, spy } = setup();
    const nonStats = () => spy.mock.calls.filter(([filters]) => filters?.queryKey?.[0] !== 'stats').length;
    invalidator.handleEvent(changed(ID, 6));
    invalidator.flush();
    expect(stale(queryKeys.documents.detail(ID))).toBe(true);
    const calls = nonStats();
    vi.advanceTimersByTime(BATCH_MS * 4);
    expect(nonStats()).toBe(calls);
  });
});

describe('rules', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it('an event for a document that is not cached refreshes it and the lists', () => {
    const { invalidator, stale, queryClient } = setup();
    queryClient.removeQueries({ queryKey: queryKeys.documents.detail(OTHER) });
    invalidator.handleEvent(changed(OTHER, 1));
    vi.advanceTimersByTime(BATCH_MS);
    expect(stale(queryKeys.documents.list({ page: 1 }))).toBe(true);
  });

  it('a cached "not found" (document: null) does not make newer events stale', () => {
    const { invalidator, stale, queryClient } = setup();
    queryClient.setQueryData(queryKeys.documents.detail(ID), { document: null });
    invalidator.handleEvent(changed(ID, 1));
    vi.advanceTimersByTime(BATCH_MS);
    expect(stale(queryKeys.documents.detail(ID))).toBe(true);
  });

  // events.md: a stale event skips only the detail; the lists may be older than it.
  it('a stale event leaves the detail alone but still refreshes the lists', () => {
    const { invalidator, spy, stale } = setup();
    invalidator.handleEvent(changed(ID, 5));
    invalidator.handleEvent(changed(ID, 1));
    vi.advanceTimersByTime(STATS_INTERVAL_MS * 2);
    expect(stale(queryKeys.documents.detail(ID))).toBe(false);
    expect(stale(queryKeys.documents.list({ page: 1 }))).toBe(true);
    expect(stale(queryKeys.failed.list({}))).toBe(true);
    const detailCalls = spy.mock.calls.filter(([filters]) => JSON.stringify(filters?.queryKey) === JSON.stringify(queryKeys.documents.detail(ID)));
    expect(detailCalls).toEqual([]);
  });

  it('the version rule is per document: a newer version of one does not make another stale', () => {
    const { invalidator, stale } = setup();
    invalidator.handleEvent(changed(OTHER, 7)); // cached 7: stale
    invalidator.handleEvent(changed(ID, 6)); // newer
    vi.advanceTimersByTime(BATCH_MS);
    expect(stale(queryKeys.documents.detail(ID))).toBe(true);
    expect(stale(queryKeys.documents.detail(OTHER))).toBe(false);
  });

  it('events never patch cached data (identity of the cached objects is unchanged)', () => {
    const { invalidator, queryClient, detailData } = setup();
    invalidator.handleEvent(changed(ID, 6));
    invalidator.handleEvent({ type: 'document.created', id: 'n', status: 'RECEIVED', department: null, at, version: 1, assignmentVersion: 1 });
    vi.advanceTimersByTime(BATCH_MS);
    expect(queryClient.getQueryData(queryKeys.documents.detail(ID))).toBe(detailData);
  });

  it('document.removed also refreshes the errors view and the statistics', () => {
    const { invalidator, stale, statsCalls } = setup();
    invalidator.handleEvent({ type: 'document.removed', id: ID, at, version: 6, assignmentVersion: 1 });
    vi.advanceTimersByTime(BATCH_MS);
    expect(stale(queryKeys.failed.list({}))).toBe(true);
    expect(statsCalls()).toBe(1);
  });

  it('document.removed marks the id at once (not after the batch window), other ids stay', () => {
    const { invalidator } = setup();
    invalidator.handleEvent({ type: 'document.removed', id: ID, at, version: 6, assignmentVersion: 1 });
    expect(isDocumentRemoved(ID)).toBe(true);
    expect(isDocumentRemoved(OTHER)).toBe(false);
  });

  it('hello after a reconnect invalidates immediately and does not wait for the batch', () => {
    const { invalidator, stale } = setup();
    invalidator.handleHello({ reconnect: true });
    expect(stale(queryKeys.documents.detail(ID))).toBe(true);
    expect(stale(queryKeys.failed.list({}))).toBe(true);
    expect(stale(queryKeys.stats.range({ from: '2026-11-01', to: '2026-11-23' }))).toBe(true);
  });
});

describe('removed documents store', () => {
  it('useDocumentRemoved re-renders when the removal arrives and when it is cleared', () => {
    const { result } = renderHook(() => useDocumentRemoved(ID));
    expect(result.current).toBe(false);
    act(() => {
      markDocumentRemoved(ID);
    });
    expect(result.current).toBe(true);
    act(() => {
      clearRemovedDocuments();
    });
    expect(result.current).toBe(false);
  });

  it('clearing an empty store notifies nobody', () => {
    let renders = 0;
    renderHook(() => {
      renders += 1;
      return useDocumentRemoved(ID);
    });
    const before = renders;
    act(() => {
      clearRemovedDocuments();
    });
    expect(renders).toBe(before);
  });
});

// The real guard and shell (which own the socket and the counts) around a stand-in view.
const shellRoutes: RouteObject[] = [
  { element: <RequireAuth />, children: [{ element: <AppShell />, children: [{ path: '*', element: <Page headingId="h" title="Skrzynka" /> }] }] },
];

describe('live updates in the shell (mock WebSocket, real timers)', () => {
  const nav = () => screen.getByRole('navigation', { name: 'Nawigacja główna' });

  it('an approval by someone else refreshes the counts in the navigation by itself', async () => {
    renderApp('/', { routes: shellRoutes });
    expect(await within(nav()).findByRole('link', { name: `Skrzynka (${String(FIXTURE_NEEDS_REVIEW)} do sprawdzenia)` })).toBeInTheDocument();
    await new Promise((resolve) => setTimeout(resolve, 100)); // let the socket connect

    await approveDocument(ID, { version: 5 });

    expect(await within(nav()).findByRole('link', { name: `Skrzynka (${String(FIXTURE_NEEDS_REVIEW - 1)} do sprawdzenia)` })).toBeInTheDocument();
  });

  it('a document that leaves a reviewer scope is marked removed and counted out', async () => {
    renderApp('/', { user: ACCOUNTING_REVIEWER, routes: shellRoutes });
    expect(await within(nav()).findByRole('link', { name: 'Skrzynka (3 do sprawdzenia)' })).toBeInTheDocument();
    await new Promise((resolve) => setTimeout(resolve, 100));

    await reclassifyDocument(ID, { version: 5, docType: 'customer_email' });

    expect(await within(nav()).findByRole('link', { name: 'Skrzynka (2 do sprawdzenia)' })).toBeInTheDocument();
    expect(isDocumentRemoved(ID)).toBe(true);
    expect(mockDb.find(ID)?.department).toBe('customer_service');
  });
});
