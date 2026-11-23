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

/**
 * The version of a document in the detail cache, if any. Detail queries keep the GraphQL
 * result (`{ document: { version } | null }`) as their data; see queryKeys.ts.
 */
export function cachedDocumentVersion(queryClient: QueryClient, id: string): number | undefined {
  const data = queryClient.getQueryData(queryKeys.documents.detail(id));
  if (data === null || typeof data !== 'object') return undefined;
  const document = 'document' in data ? data.document : data;
  if (document === null || typeof document !== 'object' || !('version' in document)) return undefined;
  return typeof document.version === 'number' ? document.version : undefined;
}

export interface LiveInvalidator {
  handleEvent: (event: DocumentEvent) => void;
  handleHello: (info: { reconnect: boolean }) => void;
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
          const cached = cachedDocumentVersion(queryClient, event.id);
          // Stale or duplicate: the cache already shows this version or a newer one.
          if (cached !== undefined && cached >= event.version) return;
          queue(queryKeys.documents.detail(event.id));
          invalidateLists();
          break;
        }
        case 'document.removed':
          markDocumentRemoved(event.id);
          // Drop the cached data; an open detail view refetches and gets null.
          void queryClient.resetQueries({ queryKey: queryKeys.documents.detail(event.id), exact: true });
          invalidateLists();
          break;
      }
    },
    handleHello({ reconnect }) {
      // Events may have been missed while disconnected: refetch everything.
      if (reconnect) void queryClient.invalidateQueries();
    },
    flush,
    dispose() {
      clearTimeout(batchTimer);
      clearTimeout(statsTimer);
      pending.clear();
    },
  };
}
