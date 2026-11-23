// Every TanStack Query key of the panel. The WebSocket invalidation (liveUpdates.ts)
// works on the prefixes below, so a view's query is refreshed by live events as long as
// its key starts with the right prefix. Keys are arrays of plain JSON values.
//
//   ['auth', 'me']                              the signed-in user (AuthProvider)
//   ['documents', 'list', ...]                  anything listing documents: inbox pages,
//                                               nav counts, status counts
//   ['documents', 'detail', id]                 one document; data = the GraphQL result
//                                               `{ document: { version, ... } | null }`
//   ['failedDocuments', ...]                    the Errors view
//   ['stats', ...]                              the Statistics view

export const queryKeys = {
  me: ['auth', 'me'] as const,

  documents: {
    /** Prefix of every document-derived query (lists and details). */
    all: ['documents'] as const,
    /** Prefix of every list of documents; invalidated by every document event. */
    lists: ['documents', 'list'] as const,
    /** One list query; `variables` are the GraphQL variables (filter, page, order). */
    list: (variables: object) => ['documents', 'list', variables] as const,
    /** The navigation counts (a list query: they change whenever lists change). */
    navCounts: ['documents', 'list', 'navCounts'] as const,
    /** Prefix of every detail query. */
    details: ['documents', 'detail'] as const,
    detail: (id: string) => ['documents', 'detail', id] as const,
  },

  failed: {
    all: ['failedDocuments'] as const,
    list: (variables: object) => ['failedDocuments', variables] as const,
  },

  stats: {
    all: ['stats'] as const,
    range: (range: { from: string; to: string }) => ['stats', range] as const,
  },
};
