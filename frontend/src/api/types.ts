// REST and WebSocket shapes of contract v1, written from docs/api/openapi.yaml
// (components.schemas). GraphQL shapes are generated (src/api/generated); this file covers
// what GraphQL does not: request and response bodies of /api, error bodies and the
// WebSocket messages. contract.test.ts checks the code lists against openapi.yaml.
import type { Department, DocumentStatus, FieldStateBasis, FindingCode, FindingKind, KnownDocType, RejectionReason, Stage, UserRole } from './enums';

// ------------------------------------------------------------------------------ errors

/** `ErrorCode` (openapi.yaml), in the order the contract lists them. */
export const ERROR_CODES = [
  'not_authenticated',
  'invalid_credentials',
  'too_many_requests',
  'forbidden',
  'origin_not_allowed',
  'not_found',
  'method_not_allowed',
  'invalid_request',
  'internal_error',
  'missing_file',
  'empty_file',
  'invalid_upload',
  'file_too_large',
  'unsupported_file_type',
  'duplicate_document',
  'document_not_found',
  'page_not_found',
  'document_version_conflict',
  'document_not_reviewable',
  'document_not_rejectable',
  'document_not_retryable',
  'document_not_stuck',
  'document_not_reclassifiable',
  'document_type_required',
  'invalid_document_data',
  'document_data_required',
  'document_data_not_supported',
  'note_required',
  'invalid_review_assignee',
  'assignment_version_conflict',
  'review_assigned_elsewhere',
  'invalid_cursor',
  'invalid_date_range',
] as const;
export type ErrorCode = (typeof ERROR_CODES)[number];

/**
 * Failures the panel detects itself, outside the contract: the request never got an
 * answer (offline, DNS, server down) or the answer was not the contract's error shape.
 */
export const CLIENT_ERROR_CODES = ['network_error', 'unexpected_response'] as const;
export type ClientErrorCode = (typeof CLIENT_ERROR_CODES)[number];

/** `FieldError`: a path into the request body (camelCase, 0-based) and a Pydantic type. */
export interface FieldError {
  path: string;
  type: string;
}

/** `ErrorDetails`: machine-readable context of an error. */
export interface ErrorDetails {
  /** The document's current status (409 on actions). */
  status?: DocumentStatus;
  /** The document's current version (409 `document_version_conflict`). */
  version?: number;
  /** The assignment's current version (409 `assignment_version_conflict`). */
  assignmentVersion?: number;
  /** Upload limit in bytes (413, optional). */
  maxBytes?: number;
  /** Seconds until the next sign-in attempt is accepted (429 `too_many_requests`). */
  retryAfter?: number;
  /** Field problems (422). */
  errors?: FieldError[];
}

/** `Error`, plus `id` which only `duplicate_document` carries. */
export interface ErrorBody {
  code: ErrorCode;
  details?: ErrorDetails;
  id?: string;
}

// -------------------------------------------------------------------------------- auth

export interface User {
  id: string;
  email: string;
  displayName: string;
  role: UserRole;
  /** Set for reviewers (their scope), null for admins. */
  department: Department | null;
}

export interface LoginRequest {
  email: string;
  password: string;
}

// --------------------------------------------------------------------------- documents

/** 202 of `POST /api/documents`. */
export interface DocumentAccepted {
  id: string;
  status: DocumentStatus;
}

/** 200/202 of every action: the document right after it. */
export interface ActionResult {
  id: string;
  status: DocumentStatus;
  version: number;
  /** The review assignment's own counter (`Document.assignmentVersion`). */
  assignmentVersion: number;
  department: Department | null;
  /** The stage queued by retry or reclassify; null for approve and reject. */
  resumedStage: Stage | null;
}

export interface ReviewAssignmentRequest {
  /** The `Document.assignmentVersion` the user saw (`409 assignment_version_conflict` when it moved on). */
  assignmentVersion: number;
  assigneeId: string | null;
  dueOn: string | null;
}

export const VAT_RATES = ['23', '8', '5', '0 KR', 'zw'] as const;
export type VatRate = (typeof VAT_RATES)[number];

export const PAYMENT_FORMS = ['1', '2', '3', '4', '5', '6', '7'] as const;
export type PaymentForm = (typeof PAYMENT_FORMS)[number];

export interface PartyInput {
  name: string;
  nip: string;
  addressLine1: string;
  addressLine2?: string | null;
  countryCode?: string;
}

export interface InvoiceLineInput {
  position: number;
  name: string;
  unit?: string | null;
  quantity?: string | null;
  unitNetPrice?: string | null;
  netValue: string;
  vatRate: VatRate;
}

export interface RateTotalInput {
  rate: VatRate;
  net: string;
  vat: string;
}

export interface PaymentInput {
  dueDate?: string | null;
  form?: PaymentForm | null;
  bankAccount?: string | null;
  paid?: boolean;
  paymentDate?: string | null;
}

/** `InvoiceInput`: the whole corrected invoice, the GraphQL `Invoice` without `__typename`. */
export interface InvoiceInput {
  number: string;
  issueDate: string;
  saleDate: string;
  placeOfIssue?: string | null;
  currency?: 'PLN';
  seller: PartyInput;
  buyer: PartyInput;
  lines: InvoiceLineInput[];
  rateTotals: RateTotalInput[];
  totalNet: string;
  totalVat: string;
  totalGross: string;
  payment: PaymentInput;
  exemptionBasis?: string | null;
}

/**
 * Every action takes the `version` the user saw; the panel always sends it, and the
 * server answers `409 document_version_conflict` if the document moved on.
 */
interface Versioned {
  version: number;
}

export interface ApproveRequest extends Versioned {
  /** Absent: approve the extracted data as it is. Present: these data become `final`. */
  data?: InvoiceInput;
}

/** `POST /api/documents/{id}/validate`: the corrected invoice to check (nothing is saved). */
export interface ValidateRequest {
  data: InvoiceInput;
}

/** `RuleFinding`: a rule result, shaped like the GraphQL `Finding` (stage `validate`). */
export interface RuleFinding {
  code: FindingCode;
  kind: FindingKind | null;
  field: string | null;
  passed: boolean;
  params: Record<string, string>;
  stage: 'validate';
}

/** `RuleFieldState`: one leaf of the corrected data, shaped like the GraphQL `FieldStateEntry`. */
export interface RuleFieldState {
  path: string;
  state: 'confirmed' | 'rule_failed';
  /**
   * The grounding evidence (contract 1.2; optional, absent = null). For corrected data
   * only a failed rule is evidence: `rule` with that rule's code, otherwise null.
   */
  basis?: FieldStateBasis | null;
  start?: number | null;
  end?: number | null;
  rule?: FindingCode | null;
  findings: RuleFinding[];
}

/**
 * 200 of `POST /validate`: what the rules say about the given data. Approving the same data
 * stores exactly this as `Document.finalFindings` / `finalFieldStates`.
 */
export interface ValidationResult {
  findings: RuleFinding[];
  fieldStates: RuleFieldState[];
}

export interface RejectRequest extends Versioned {
  reason: RejectionReason;
  /** Required for `other`; at most 2000 characters. */
  note?: string;
}

export type RetryRequest = Versioned;

export interface ReclassifyRequest extends Versioned {
  docType: KnownDocType;
}

// --------------------------------------------------------------------------- WebSocket

export interface WsHello {
  type: 'hello';
  protocol: 1;
  heartbeatSeconds: number;
  at: string;
}

export interface WsPing {
  type: 'ping';
  at: string;
}

export interface DocumentCreatedEvent {
  type: 'document.created';
  id: string;
  status: DocumentStatus;
  department: Department | null;
  at: string;
  version: number;
  assignmentVersion: number;
}

export interface DocumentStatusChangedEvent {
  type: 'document.status_changed';
  id: string;
  status: DocumentStatus;
  department: Department | null;
  at: string;
  version: number;
  assignmentVersion: number;
}

export interface DocumentRemovedEvent {
  type: 'document.removed';
  id: string;
  at: string;
  version: number;
  assignmentVersion: number;
}

export type DocumentEvent = DocumentCreatedEvent | DocumentStatusChangedEvent | DocumentRemovedEvent;

/** `WsServerMessage`: everything the server sends on /ws. */
export type WsServerMessage = WsHello | WsPing | DocumentEvent;

/** `WsClientMessage`: everything the client sends on /ws. */
export interface WsPong {
  type: 'pong';
}

/** WebSocket close codes the panel reacts to (events.md, "Close codes"). */
export const WS_CLOSE = {
  normal: 1000,
  goingAway: 1001,
  abnormal: 1006,
  serverError: 1011,
  tryAgainLater: 1013,
  invalidMessage: 4400,
  notAuthenticated: 4401,
  heartbeatTimeout: 4408,
} as const;
