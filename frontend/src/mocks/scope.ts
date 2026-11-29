// The mock's twin of the backend's `scope_documents` (docs/api/README.md, "Roles and
// department scope") and of what each role may see in a document.
import type { User } from '../api/types';
import { computeActions } from './actions';
import type { DocumentRecord } from './fixtures';

/** Admins see everything; a reviewer their department plus their own department-less uploads. */
export function canSee(user: User, document: Pick<DocumentRecord, 'department' | 'uploadedBy'>): boolean {
  if (user.role === 'admin') return true;
  if (document.department === null || document.department === undefined) {
    return document.uploadedBy?.id === user.id;
  }
  return document.department === user.department;
}

/**
 * The document as `user` receives it at `now`: `availableActions` for their role (only
 * admins retry stuck documents), technical stage messages for admins only.
 */
export function projectFor(user: User, document: DocumentRecord, now: Date = new Date()): DocumentRecord {
  const availableActions = computeActions(document, user.role, now);
  if (user.role === 'admin') return { ...document, availableActions };
  return {
    ...document,
    availableActions,
    stageRuns: document.stageRuns.map((run) => ({ ...run, errorMessage: null })),
  };
}
