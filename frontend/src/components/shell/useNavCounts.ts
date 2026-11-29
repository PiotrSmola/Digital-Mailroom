import { useQuery } from '@tanstack/react-query';

import type { DocumentStatus } from '../../api/enums';
import { gqlRequest } from '../../api/graphql';
import { queryKeys } from '../../api/queryKeys';
import { NavCountsDocument } from './navCounts.generated';

export type NavCounts = Partial<Record<DocumentStatus, number>>;

/**
 * Documents per status for the navigation badges. Its key is under the document lists,
 * so every live event refreshes it with them.
 */
export function useNavCounts() {
  return useQuery({
    queryKey: queryKeys.documents.navCounts,
    queryFn: ({ signal }) => gqlRequest(NavCountsDocument, {}, signal),
    select: (data): NavCounts =>
      Object.fromEntries(data.documents.statusCounts.map(({ status, count }) => [status, count])),
  });
}
