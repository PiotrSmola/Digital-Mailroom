// `availableActions` exactly as the contract's table defines them (docs/api/README.md,
// "Roles and department scope"): from the status, the type, the data, the role and, for
// a document stuck in processing, the time.
import { PROCESSING_STATUSES, type DocumentAction, type DocumentStatus, type Stage, type UserRole } from '../api/enums';
import type { DocumentRecord } from './fixtures';

/** A processing document unchanged for longer than this is stuck: an admin may retry it. */
export const STUCK_AFTER_MS = 15 * 60 * 1000;

/** The stage that takes a processing status as its input (what a stuck retry queues again). */
export const STAGE_OF_PROCESSING_STATUS: Record<(typeof PROCESSING_STATUSES)[number], Stage> = {
  RECEIVED: 'text',
  TEXT_READY: 'classify',
  CLASSIFIED: 'extract',
  EXTRACTED: 'validate',
};

export function isProcessing(status: DocumentStatus): status is (typeof PROCESSING_STATUSES)[number] {
  return (PROCESSING_STATUSES as readonly DocumentStatus[]).includes(status);
}

/** In a processing status and unchanged for more than 15 minutes. */
export function isStuck(document: Pick<DocumentRecord, 'status' | 'updatedAt'>, now: Date): boolean {
  return isProcessing(document.status) && now.getTime() - Date.parse(document.updatedAt) > STUCK_AFTER_MS;
}

/** The actions `role` may take on `document` at `now` (the fixtures show the admin's). */
export function computeActions(
  document: Pick<DocumentRecord, 'status' | 'docType' | 'extracted' | 'updatedAt'>,
  role: UserRole = 'admin',
  now: Date = new Date(),
): DocumentAction[] {
  if (document.status === 'FAILED') return ['retry', 'reject'];
  if (isProcessing(document.status)) return role === 'admin' && isStuck(document, now) ? ['retry'] : [];
  if (document.status !== 'NEEDS_REVIEW') return [];
  if (document.docType === 'unknown' || document.docType === null || document.docType === undefined) {
    return ['reject', 'reclassify'];
  }
  if (document.docType === 'invoice') {
    return document.extracted
      ? ['approve', 'approve_with_corrections', 'reject', 'reclassify']
      : ['approve_with_corrections', 'reject', 'reclassify'];
  }
  // Other known types have no data schema until stage 6: approved without data.
  return ['approve', 'reject', 'reclassify'];
}
