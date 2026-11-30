import { useQuery } from '@tanstack/react-query';

import { gqlRequest } from '../../api/graphql';
import { queryKeys } from '../../api/queryKeys';
import { DocumentDetailDocument } from './documentDetail.generated';

/**
 * One document with everything the review screen shows. The data is the GraphQL result
 * (`{ document }`) under `queryKeys.documents.detail(id)`, so live events refetch it and
 * stale events (version not above the cached one) are ignored.
 */
export function useDocumentDetail(id: string) {
  return useQuery({
    queryKey: queryKeys.documents.detail(id),
    queryFn: ({ signal }) => gqlRequest(DocumentDetailDocument, { id }, signal),
  });
}
