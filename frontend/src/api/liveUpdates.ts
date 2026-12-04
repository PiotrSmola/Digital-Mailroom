// What the panel does with WebSocket events (docs/api/events.md, "What the panel does
// with events"): events only invalidate TanStack queries, they never patch cached data.
import type { QueryClient, QueryKey } from '@tanstack/react-query';
import { useSyncExternalStore } from 'react';

import { queryKeys } from './queryKeys';
import type { DocumentEvent } from './types';

/** Invalidations are collected for this long, so a burst refetches each query once. */
export const BATCH_MS = 250;
/** Statistics are refetched at most this often. */
export const STATS_INTERVAL_MS = 10_000;

// --------------------------------------------------------------- removed documents

// Ids of documents that left the user's scope while the panel was open. A detail view
// whose `document(id)` comes back null checks this to say "no longer available to you"
// instead of "not found".
const removedIds = new Set<string>();
const removedListeners = new Set<() => void>();
let removedSnapshot = 0;

function emitRemoved(): void {
  removedSnapshot += 1;
  for (const listener of removedListeners) listener();
}

export function markDocumentRemoved(id: string): void {
  removedIds.add(id);
  emitRemoved();
}

export function isDocumentRemoved(id: string): boolean {
  return removedIds.has(id);
}

/** Forget every removal (on sign-out, and between tests). */
export function clearRemovedDocuments(): void {
  if (removedIds.size === 0) return;
  removedIds.clear();
  emitRemoved();
}

/** True once a `document.removed` event arrived for `id` (re-renders when it does). */
export function useDocumentRemoved(id: string): boolean {
  useSyncExternalStore(
    (listener) => {
      removedListeners.add(listener);
      return () => removedListeners.delete(listener);
    },
    () => removedSnapshot,
  );
  return removedIds.has(id);
}

// ------------------------------------------------------------------ invalidation

/** The two counters of a document: its `version` and the assignment's own `assignmentVersion`. */
export interface DocumentVersions {
  version: number;
  assignmentVersion: number;
}

/**
 * The versions of a document in the detail cache, if any. Detail queries keep the GraphQL
 * result (`{ document: { version, assignmentVersion } | null }`) as their data; see
 * queryKeys.ts. A cached document without `assignmentVersion` counts as 0 (any event is newer).
 */
export function cachedDocumentVersions(queryClient: QueryClient, id: string): DocumentVersions | undefined {
  const data = queryClient.getQueryData(queryKeys.documents.detail(id));
  if (data === null || typeof data !== 'object') return undefined;
  const document = 'document' in data ? data.document : data;
  if (document === null || typeof document !== 'object' || !('version' in document)) return undefined;
  if (typeof document.version !== 'number') return undefined;
  const assignmentVersion =
    'assignmentVersion' in document && typeof document.assignmentVersion === 'number' ? document.assignmentVersion : 0;
  return { version: document.version, assignmentVersion };
}

/**
 * Whether an event's versions are newer than the cached ones (events.md): a greater
 * `version`, or the same `version` with a greater `assignmentVersion` (an assignment
 * changes only the latter). Anything else is stale or a duplicate.
 */
export function isNewerThan(event: DocumentVersions, cached: DocumentVersions): boolean {
  return event.version > cached.version || (event.version === cached.version && event.assignmentVersion > cached.assignmentVersion);
}

export interface LiveInvalidator {
  handleEvent: (event: DocumentEvent) => void;
  /** Every `hello` (the first one too): refetch every query (the session only after a user change). */
  handleHello: (info: { reconnect: boolean; userChanged?: boolean }) => void;
  /** Runs pending invalidations now (tests) . */
  flush: () => void;
  dispose: () => void;
}

export function createLiveInvalidator(queryClient: QueryClient): LiveInvalidator {
  const pending = new Map<string, QueryKey>();
  let batchTimer: ReturnType<typeof setTimeout> | undefined;
  let statsTimer: ReturnType<typeof setTimeout> | undefined;
  let lastStatsAt = Number.NEGATIVE_INFINITY;

  const flush = () => {
    clearTimeout(batchTimer);
    batchTimer = undefined;
    const keys = [...pending.values()];
    pending.clear();
    for (const queryKey of keys) {
      void queryClient.invalidateQueries({ queryKey });
    }
  };

  const queue = (queryKey: QueryKey) => {
    pending.set(JSON.stringify(queryKey), queryKey);
    batchTimer ??= setTimeout(flush, BATCH_MS);
  };

  const invalidateStats = () => {
    if (statsTimer !== undefined) return;
    const wait = Math.max(0, lastStatsAt + STATS_INTERVAL_MS - Date.now());
    statsTimer = setTimeout(() => {
      statsTimer = undefined;
      lastStatsAt = Date.now();
      void queryClient.invalidateQueries({ queryKey: queryKeys.stats.all });
    }, Math.max(wait, BATCH_MS));
  };

  const invalidateLists = () => {
    queue(queryKeys.documents.lists);
    queue(queryKeys.failed.all);
    invalidateStats();
  };

  return {
    handleEvent(event) {
      switch (event.type) {
        case 'document.created':
          invalidateLists();
          break;
        case 'document.status_changed': {
          const cached = cachedDocumentVersions(queryClient, event.id);
          // The detail (and its journal, which lives under the same key) is skipped when it
          // already shows these versions or newer ones (a stale or duplicate event). The
          // lists are refetched anyway: they may be older than the detail (fetched before
          // it, or kept as placeholder data).
          if (cached === undefined || isNewerThan(event, cached)) {
            queue(queryKeys.documents.detail(event.id));
          } else {
            // The journal can still be older even if the detail has refetched.
            queue(queryKeys.documents.reviewHistory(event.id));
          }
          invalidateLists();
          break;
        }
        case 'document.removed':
          markDocumentRemoved(event.id);
          // Drop the cached data; an open detail view refetches and gets null.
          void queryClient.resetQueries({ queryKey: queryKeys.documents.detail(event.id), exact: true });
          void queryClient.resetQueries({ queryKey: queryKeys.documents.reviewHistory(event.id), exact: true });
          invalidateLists();
          break;
      }
    },
    handleHello({ userChanged = false }) {
      // The subscription is live from `hello` on. Anything that changed before (while
      // disconnected, or between the first page load and the first subscription) was not
      // announced: refetch everything, on the first connection too. What is still
      // queued is covered by this. The session (`['auth', 'me']`) is refetched only when
      // the server closed the last socket because the user's role or department changed
      // (1000 `user_changed`); otherwise it is still right (the socket opened with it).
      clearTimeout(batchTimer);
      batchTimer = undefined;
      pending.clear();
      void queryClient.invalidateQueries({
        predicate: (query) =>
          userChanged || !(query.queryKey[0] === queryKeys.me[0] && query.queryKey[1] === queryKeys.me[1]),
      });
    },
    flush,
    dispose() {
      clearTimeout(batchTimer);
      clearTimeout(statsTimer);
      pending.clear();
    },
  };
}
