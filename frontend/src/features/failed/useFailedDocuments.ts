import { keepPreviousData, useQuery } from '@tanstack/react-query';

import { gqlRequest } from '../../api/graphql';
import { queryKeys } from '../../api/queryKeys';
import {
  FailedDocumentsDocument,
  type FailedDocumentRowFragment,
  type FailedDocumentsQueryVariables,
} from './failedDocuments.generated';

export type FailedDocumentRow = FailedDocumentRowFragment;

/** Rows per page of the Errors view. */
export const FAILED_PAGE_SIZE = 25;

/** One page of `failedDocuments`; live events refresh it (`['failedDocuments', ...]`). */
export function useFailedDocuments(variables: FailedDocumentsQueryVariables) {
  return useQuery({
    queryKey: queryKeys.failed.list(variables),
    queryFn: ({ signal }) => gqlRequest(FailedDocumentsDocument, variables, signal),
    // Paging keeps the old page on screen until the new one is in.
    placeholderData: keepPreviousData,
  });
}

/**
 * The English technical message of the run that failed (admins only: the API returns
 * null for reviewers). The failing run is the last `failed` run of the failed stage.
 */
export function technicalMessage(document: FailedDocumentRow): string | null {
  const stage = document.failure?.stage;
  for (let index = document.stageRuns.length - 1; index >= 0; index -= 1) {
    const run = document.stageRuns[index];
    if (run && run.stage === stage && run.outcome === 'failed') return run.errorMessage ?? null;
  }
  return null;
}
