// The mock's twin of the backend's `scope_documents` (docs/api/README.md, "Roles and
// department scope") and of what each role may see in a document.
import type { DocumentAction } from '../api/enums';
import type { User } from '../api/types';
import { warsawDay } from '../lib/format';
import { computeActions } from './actions';
import { MOCK_USERS, type DocumentRecord } from './fixtures';

/** Admins see everything; a reviewer their department plus their own department-less uploads. */
export function canSee(user: Pick<User, 'id' | 'role' | 'department'>, document: Pick<DocumentRecord, 'department' | 'uploadedBy'>): boolean {
  if (user.role === 'admin') return true;
  if (document.department === null || document.department === undefined) {
    return document.uploadedBy?.id === user.id;
  }
  return document.department === user.department;
}

export function reviewPending(document: DocumentRecord): boolean {
  return document.status === 'NEEDS_REVIEW' || (
    document.status === 'FAILED' && document.docType === 'invoice'
    && document.failure?.stage === 'export' && document.failure.errorCode === 'webhook_rejected'
    && document.stageRuns.some((run) => run.stage === 'export' && /^the receiver refused the invoice: HTTP 422(?: |$)/.test(run.errorMessage ?? ''))
  );
}

/**
 * The assignee who counts: one who can still see the document (a role or department
 * change leaves the review unassigned, README "Assignments gate the actions").
 */
export function visibleAssignee(document: DocumentRecord): { id: string; displayName: string } | null {
  const assignee = document.reviewAssignment?.assignee;
  if (!assignee) return null;
  const user = MOCK_USERS.find((candidate) => candidate.id === assignee.id);
  return user && canSee(user, document) ? assignee : null;
}

/** A pending review held by another user: a reviewer may not decide on it (contract D4). */
export function assignedElsewhere(user: User, document: DocumentRecord): boolean {
  const owner = visibleAssignee(document);
  return user.role !== 'admin' && owner !== null && owner.id !== user.id && reviewPending(document);
}

/** The actions a reviewer loses while another reviewer holds the review. */
const DECISIONS: ReadonlySet<DocumentAction> = new Set(['approve', 'approve_with_corrections', 'reject', 'retry', 'reclassify']);

export function assigneeOptions(user: User, document: DocumentRecord) {
  const ownerId = visibleAssignee(document)?.id;
  if (!reviewPending(document) || (user.role !== 'admin' && ownerId && ownerId !== user.id)) return null;
  const options = user.role === 'admin'
    ? MOCK_USERS.filter((candidate) => canSee(candidate, document))
    : [user];
  return options.map(({ id, displayName }) => ({ id, displayName }))
    .sort((left, right) => left.displayName.localeCompare(right.displayName) || left.id.localeCompare(right.id));
}

/**
 * The document as `user` receives it at `now`: `availableActions` for their role (only
 * admins retry stuck documents; none of the decisions while another reviewer holds the
 * review), technical stage messages for admins only.
 */
export function projectFor(user: User, document: DocumentRecord, now: Date = new Date()): DocumentRecord {
  const elsewhere = assignedElsewhere(user, document);
  const availableActions = computeActions(document, user.role, now).filter((action) => !elsewhere || !DECISIONS.has(action));
  const { assignee = null, dueOn = null } = document.reviewAssignment ?? {};
  const pending = reviewPending(document);
  const reviewAssignment = pending || assignee || dueOn ? {
    pending, assignee, dueOn,
    overdue: pending && Boolean(dueOn && dueOn < warsawDay(now.toISOString())),
    assigneeOptions: assigneeOptions(user, document),
  } : null;
  if (user.role === 'admin') return { ...document, availableActions, reviewAssignment };
  return {
    ...document,
    availableActions,
    reviewAssignment,
    stageRuns: document.stageRuns.map((run) => ({ ...run, errorMessage: null })),
  };
}
