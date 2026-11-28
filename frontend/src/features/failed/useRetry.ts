import { useCallback, useState } from 'react';
import { useTranslation } from 'react-i18next';

import { useDocumentAction, isStaleDocumentError } from '../../api/useDocumentAction';
import { toast } from '../../components/ui/toast-store';
import { enumLabel } from '../../lib/codes';
import type { FailedDocumentRow } from './useFailedDocuments';

export interface RetryState {
  /** Ids whose retry is running. */
  pending: ReadonlySet<string>;
  /** Errors to show next to a row's button (stale answers are handled by a notification). */
  errors: ReadonlyMap<string, unknown>;
  retry: (document: FailedDocumentRow) => void;
}

/**
 * "Retry" for every row of the list. Several rows can be retried at once, each with the
 * `version` the user saw. On success the list is refetched (useDocumentAction) and the
 * row disappears once the document has left FAILED; `onRetried` lets the page keep the
 * keyboard focus in a sensible place.
 */
export function useRetry({ onRetried }: { onRetried?: (document: FailedDocumentRow) => void } = {}): RetryState {
  const { t } = useTranslation('failed');
  const action = useDocumentAction();
  const { mutateAsync } = action;
  const [pending, setPending] = useState<ReadonlySet<string>>(() => new Set());
  const [errors, setErrors] = useState<ReadonlyMap<string, unknown>>(() => new Map());

  const retry = useCallback(
    (document: FailedDocumentRow) => {
      const { id } = document;
      setPending((current) => new Set(current).add(id));
      setErrors((current) => {
        if (!current.has(id)) return current;
        const next = new Map(current);
        next.delete(id);
        return next;
      });
      mutateAsync({ action: 'retry', id, request: { version: document.version } })
        .then((result) => {
          const stage = result.resumedStage ?? document.failure?.stage;
          toast({
            tone: 'success',
            title: t('retried'),
            description: t('retriedBody', {
              filename: document.file.filename,
              stage: stage ? enumLabel('Stage', stage) : '',
            }),
          });
          onRetried?.(document);
        })
        .catch((error: unknown) => {
          // A stale answer (changed meanwhile; no longer FAILED: `document_not_retryable`,
          // or already restarted elsewhere and processing: `document_not_stuck`) is
          // announced by useDocumentAction and refetched; the row shows the fresh state.
          if (isStaleDocumentError(error)) return;
          setErrors((current) => new Map(current).set(id, error));
        })
        .finally(() => {
          setPending((current) => {
            const next = new Set(current);
            next.delete(id);
            return next;
          });
        });
    },
    [mutateAsync, onRetried, t],
  );

  return { pending, errors, retry };
}
