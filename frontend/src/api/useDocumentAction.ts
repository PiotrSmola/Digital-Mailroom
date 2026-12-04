import { useMutation, useQueryClient, type QueryClient } from '@tanstack/react-query';

import { toast } from '../components/ui/toast-store';
import { errorMessage } from '../lib/codes';
import i18n from '../lib/i18n';
import { approveDocument, assignDocumentReview, reclassifyDocument, rejectDocument, retryDocument } from './documents';
import { isApiError, type ApiError } from './errors';
import { markDocumentRemoved } from './liveUpdates';
import { queryKeys } from './queryKeys';
import type { ActionResult, ApproveRequest, ReclassifyRequest, RejectRequest, RetryRequest, ReviewAssignmentRequest, User } from './types';

/**
 * One review action with the version the user saw (`request.version`; for an assignment,
 * `request.assignmentVersion`).
 */
export type DocumentActionInput =
  | { action: 'approve'; id: string; request: ApproveRequest }
  | { action: 'assign'; id: string; request: ReviewAssignmentRequest }
  | { action: 'reject'; id: string; request: RejectRequest }
  | { action: 'retry'; id: string; request: RetryRequest }
  | { action: 'reclassify'; id: string; request: ReclassifyRequest };

function run(input: DocumentActionInput): Promise<ActionResult> {
  switch (input.action) {
    case 'approve':
      return approveDocument(input.id, input.request);
    case 'assign':
      return assignDocumentReview(input.id, input.request);
    case 'reject':
      return rejectDocument(input.id, input.request);
    case 'retry':
      return retryDocument(input.id, input.request);
    case 'reclassify':
      return reclassifyDocument(input.id, input.request);
  }
}

/**
 * Answers meaning "what you saw is out of date": the document moved on (version), its
 * assignment moved on (assignmentVersion), its status no longer allows the action, or the
 * review was assigned to another reviewer meanwhile (`403 review_assigned_elsewhere`: the
 * refetched document then offers no actions and says who holds it). The panel refetches
 * and says so.
 */
const STALE_CODES = new Set([
  'document_version_conflict',
  'assignment_version_conflict',
  'review_assigned_elsewhere',
  'document_not_reviewable',
  'document_not_rejectable',
  'document_not_retryable',
  'document_not_stuck',
  'document_not_reclassifiable',
]);

export function isStaleDocumentError(error: unknown): error is ApiError {
  return isApiError(error) && STALE_CODES.has(error.code);
}

/**
 * Whether the document is still in the user's scope after the action (README, "Roles and
 * department scope"): a reviewer sees their department only, so reclassifying into another
 * department takes the document away from them.
 */
function leftScope(queryClient: QueryClient, result: ActionResult): boolean {
  const user = queryClient.getQueryData<User | null>(queryKeys.me);
  if (!user || user.role === 'admin' || result.department === null) return false;
  return result.department !== user.department;
}

function refreshDocument(queryClient: QueryClient, id: string): void {
  void queryClient.invalidateQueries({ queryKey: queryKeys.documents.detail(id) });
  void queryClient.invalidateQueries({ queryKey: queryKeys.documents.lists });
  void queryClient.invalidateQueries({ queryKey: queryKeys.failed.all });
}

/**
 * "What you saw is out of date" for document `id`: refetch it (and the lists) and say so
 * in a notification. Also for calls outside this hook that meet a stale answer (`POST
 * /validate` before the approval dialog).
 */
export function reportStaleDocument(queryClient: QueryClient, id: string, error: ApiError): void {
  refreshDocument(queryClient, id);
  toast({ tone: 'warning', title: i18n.t('document.changed'), description: errorMessage(error) });
}

interface UseDocumentActionOptions {
  onSuccess?: (result: ActionResult, input: DocumentActionInput) => void;
  /** Called for every failure, after the stale-document handling below. */
  onError?: (error: unknown, input: DocumentActionInput) => void;
}

/**
 * Runs a review action (approve, reject, retry, reclassify) as a TanStack mutation.
 *
 * - Send the `version` the user saw in `request.version`; the server refuses an action on
 *   a document that changed since (`409 document_version_conflict`).
 * - On success the document, the lists and the Errors view are refetched (the WebSocket
 *   event would do the same a moment later; this keeps the acting tab instant). A
 *   reclassification into a department outside a reviewer's scope marks the document
 *   removed (`useDocumentRemoved`), as the `document.removed` event would.
 * - On a stale answer (version conflict, status no longer allows it) the document is
 *   refetched and a notification tells the user to check the current version. Other
 *   errors are left to the view (`mutation.error`, e.g. field errors in a form).
 */
export function useDocumentAction({ onSuccess, onError }: UseDocumentActionOptions = {}) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: run,
    onSuccess: (result, input) => {
      if (input.action === 'reclassify' && leftScope(queryClient, result)) {
        // The detail view now says "no longer available to you" instead of "not found".
        markDocumentRemoved(input.id);
        void queryClient.resetQueries({ queryKey: queryKeys.documents.detail(input.id), exact: true });
      }
      refreshDocument(queryClient, input.id);
      onSuccess?.(result, input);
    },
    onError: (error, input) => {
      if (isStaleDocumentError(error)) reportStaleDocument(queryClient, input.id, error);
      onError?.(error, input);
    },
  });
}
