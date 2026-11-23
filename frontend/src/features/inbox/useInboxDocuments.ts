import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import { useSearchParams } from 'react-router';

import { isApiError } from '../../api/errors';
import { gqlRequest } from '../../api/graphql';
import { queryKeys } from '../../api/queryKeys';
import { PAGE_SIZE, parseFilters, toDocumentFilter, writeFilters, type InboxFilters } from './filters';
import { InboxDocumentsDocument, type InboxDocumentsQueryVariables } from './inboxDocuments.generated';

/** The filters from the URL and a way to change them (history entries, scroll kept). */
export function useInboxFilters() {
  const [params, setParams] = useSearchParams();
  const filters = useMemo(() => parseFilters(params), [params]);

  const update = useMemo(
    () =>
      (patch: Partial<InboxFilters>, { replace = false }: { replace?: boolean } = {}) => {
        setParams((current) => writeFilters(current, { ...parseFilters(current), ...patch }), {
          replace,
          preventScrollReset: true,
        });
      },
    [setParams],
  );

  return { filters, update };
}

/**
 * One page of the inbox. The contract pages forwards only, so the cursors of the visited
 * pages are kept to go back; they reset when the filter or the order changes, and on
 * `invalid_cursor` (the list changed under the cursor).
 */
export function useInboxDocuments(filters: InboxFilters) {
  const filter = useMemo(() => toDocumentFilter(filters), [filters]);
  const listKey = JSON.stringify({ filter, order: filters.order });
  const [paging, setPaging] = useState<{ key: string; cursors: (string | null)[] }>({ key: listKey, cursors: [null] });
  const cursors = paging.key === listKey ? paging.cursors : [null];
  const after = cursors[cursors.length - 1] ?? null;

  const variables: InboxDocumentsQueryVariables = useMemo(
    () => ({ filter, order: filters.order, page: after ? { first: PAGE_SIZE, after } : { first: PAGE_SIZE } }),
    [filter, filters.order, after],
  );

  const query = useQuery({
    queryKey: queryKeys.documents.list(variables),
    queryFn: ({ signal }) => gqlRequest(InboxDocumentsDocument, variables, signal),
    // Paging and filtering keep the old rows until the new ones are in.
    placeholderData: keepPreviousData,
  });

  const invalidCursor = cursors.length > 1 && isApiError(query.error, 'invalid_cursor');
  useEffect(() => {
    if (!invalidCursor) return;
    // Back to the first page: the queued update runs after this render.
    queueMicrotask(() => {
      setPaging({ key: listKey, cursors: [null] });
    });
  }, [invalidCursor, listKey]);

  const endCursor = query.data?.documents.pageInfo.endCursor ?? null;
  return {
    query,
    variables,
    /** Identifies the rows shown: the same key refetched means a live update. */
    dataKey: query.data && !query.isPlaceholderData ? JSON.stringify(variables) : null,
    page: cursors.length,
    next: () => {
      if (endCursor) setPaging({ key: listKey, cursors: [...cursors, endCursor] });
    },
    previous: () => {
      if (cursors.length > 1) setPaging({ key: listKey, cursors: cursors.slice(0, -1) });
    },
  };
}

/** A CSS media query as React state (e.g. the table layout from 768 px). */
export function useMediaQuery(query: string): boolean {
  return useSyncExternalStore(
    (listener) => {
      const list = window.matchMedia(query);
      list.addEventListener('change', listener);
      return () => {
        list.removeEventListener('change', listener);
      };
    },
    () => window.matchMedia(query).matches,
  );
}
