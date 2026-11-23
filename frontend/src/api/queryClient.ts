import { QueryClient } from '@tanstack/react-query';

import { isRetryable } from './errors';

/** At most this many automatic retries of a failed read (network or server errors only). */
const MAX_RETRIES = 2;

/**
 * The panel's query client. Reads are retried only when a retry can help (network and
 * 5xx); a 4xx answer is final. Data stays fresh for 30 s: live events invalidate what
 * changed, so there is no need to refetch on every mount. Mutations never retry (an
 * action must not run twice).
 */
export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        retry: (failureCount, error) => failureCount < MAX_RETRIES && isRetryable(error),
        refetchOnWindowFocus: true,
      },
      mutations: { retry: false },
    },
  });
}
