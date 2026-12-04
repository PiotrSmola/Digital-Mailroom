// Every code family of the contract as an ordered list, for filters, legends, selects and
// the translation test. Each list is checked against docs/api/schema.graphql (values and
// declaration order) in contract.test.ts, so adding a value to the schema without adding
// it here (and to the translations) fails the gate.
import type {
  ContentKind,
  Department,
  DocType,
  DocumentAction,
  DocumentOrder,
  DocumentStatus,
  FieldState,
  FieldStateBasis,
  FindingCode,
  FindingKind,
  RejectionReason,
  ReviewAction,
  ReviewDecision,
  Stage,
  StageErrorCode,
  StageOutcome,
  UserRole,
} from './generated/schema';

export type {
  ContentKind,
  Department,
  DocType,
  DocumentAction,
  DocumentOrder,
  DocumentStatus,
  FieldState,
  FieldStateBasis,
  FindingCode,
  FindingKind,
  RejectionReason,
  ReviewAction,
  ReviewDecision,
  Stage,
  StageErrorCode,
  StageOutcome,
  UserRole,
};

/** Pipeline order (the schema's declaration order). */
export const DOCUMENT_STATUSES = [
  'RECEIVED',
  'TEXT_READY',
  'CLASSIFIED',
  'EXTRACTED',
  'NEEDS_REVIEW',
  'APPROVED',
  'REJECTED',
  'EXPORTED',
  'FAILED',
] as const satisfies readonly DocumentStatus[];

/**
 * Statuses of a document still moving through the pipeline on its own. An admin may
 * `retry` one that has not changed for 15 minutes (stuck); `availableActions` says when.
 */
export const PROCESSING_STATUSES = [
  'RECEIVED',
  'TEXT_READY',
  'CLASSIFIED',
  'EXTRACTED',
] as const satisfies readonly DocumentStatus[];

export const STAGES = ['text', 'classify', 'extract', 'validate', 'export'] as const satisfies readonly Stage[];

export const STAGE_OUTCOMES = ['ok', 'retry', 'failed', 'skipped'] as const satisfies readonly StageOutcome[];

export const DOC_TYPES = [
  'invoice',
  'trainee_request',
  'customer_email',
  'unknown',
] as const satisfies readonly DocType[];

/** A type a person can choose when reclassifying (`unknown` cannot be chosen). */
export const KNOWN_DOC_TYPES = [
  'invoice',
  'trainee_request',
  'customer_email',
] as const satisfies readonly DocType[];
export type KnownDocType = (typeof KNOWN_DOC_TYPES)[number];

export const DEPARTMENTS = [
  'accounting',
  'trainee_office',
  'customer_service',
] as const satisfies readonly Department[];

/** The department a document type routes to (`unknown` has none). */
export const DEPARTMENT_OF_TYPE: Record<KnownDocType, Department> = {
  invoice: 'accounting',
  trainee_request: 'trainee_office',
  customer_email: 'customer_service',
};

export const CONTENT_KINDS = ['xml', 'text', 'image', 'email'] as const satisfies readonly ContentKind[];

export const FIELD_STATES = [
  'confirmed',
  'uncertain',
  'rule_failed',
  'model_judgement',
] as const satisfies readonly FieldState[];

/** What a field state rests on (contract 1.2, `FieldStateEntry.basis`). */
export const FIELD_STATE_BASES = ['xml', 'source_text', 'rule'] as const satisfies readonly FieldStateBasis[];

export const USER_ROLES = ['admin', 'reviewer'] as const satisfies readonly UserRole[];

export const FINDING_CODES = [
  'line_positions',
  'line_net_value',
  'rate_totals',
  'totals',
  'due_date',
  'payment',
  'seller_nip',
  'buyer_nip',
  'bank_account',
  'bank_account_changed',
  'new_supplier_account',
  'bank_account_other_seller',
  'seller_name_other_nip',
  'exemption_basis',
  'buyer_organization',
  'seller_not_buyer',
  'issue_date',
  'duplicate',
  'trainee_number_format',
  'request_kind',
  'trainee_registry',
  'request_date',
  'sender_address',
  'email_category',
  'email_urgency',
  'unknown_doc_type',
  'fake_provider_unknown_file',
  'unsupported_variant',
  'no_extractor_for_type',
  'ksef_schema_invalid',
  'invalid_extraction',
  'invalid_model_answer',
] as const satisfies readonly FindingCode[];

/** The kinds of `unsupported_variant` (`extraction/ksef/variants.py` UnsupportedVariant). */
export const UNSUPPORTED_VARIANTS = [
  'not_fa3',
  'correction',
  'advance',
  'settlement',
  'simplified',
  'foreign_currency',
  'margin_scheme',
  'reverse_charge',
  'split_payment',
  'cash_accounting',
  'self_billing',
  'new_means_of_transport',
  'triangular',
  'cross_border',
  'special_procedure',
  'taxi_lump_sum',
  'buyer_without_nip',
  'settlement_adjustment',
  'gross_pricing',
  'discount',
  'historical_vat_rate',
  'no_lines',
  'incomplete_line',
  'buyer_incomplete',
  'partial_payment',
] as const satisfies readonly FindingKind[];

export const FINDING_KINDS = [
  'not_sequential',
  'mismatch',
  'missing_rate',
  'unexpected_rate',
  'duplicate_rate',
  'net_mismatch',
  'vat_mismatch',
  'gross_mismatch',
  'before_issue_date',
  'checksum',
  'missing',
  'unexpected',
  'paid_without_date',
  'date_without_paid',
  'not_organization',
  'same_as_buyer',
  'organization_seller',
  'after_reference_date',
  'already_received',
  'invalid_format',
  'not_allowed',
  'unknown_trainee',
  'name_mismatch',
  'unknown_course',
  'not_enrolled',
  'invalid_address',
  ...UNSUPPORTED_VARIANTS,
  'ksef_xml',
  'model',
] as const satisfies readonly FindingKind[];

export const STAGE_ERROR_CODES = [
  'unexpected_error',
  'stage_timeout',
  'invalid_stage_result',
  'file_not_found',
  'unsupported_file_type',
  'corrupt_file',
  'llm_provider_not_configured',
  'llm_provider_unavailable',
  'llm_request_rejected',
  'invalid_stage_input',
  'export_invalid_data',
  'no_exporter_for_type',
  'webhook_timeout',
  'webhook_unreachable',
  'webhook_busy',
  'webhook_server_error',
  'webhook_rejected',
  'webhook_unexpected_status',
  'webhook_unexpected_response',
] as const satisfies readonly StageErrorCode[];

export const REJECTION_REASONS = [
  'duplicate',
  'not_for_organization',
  'illegible',
  'incorrect_content',
  'unsupported_document',
  'other',
] as const satisfies readonly RejectionReason[];

export const DOCUMENT_ACTIONS = [
  'approve',
  'approve_with_corrections',
  'reject',
  'retry',
  'reclassify',
] as const satisfies readonly DocumentAction[];

/** A human action in the review journal (`ReviewHistoryEntry.action`). */
export const REVIEW_ACTIONS = ['assign', 'approve', 'reject', 'retry', 'reclassify'] as const satisfies readonly ReviewAction[];

export const REVIEW_DECISIONS = ['approved', 'rejected'] as const satisfies readonly ReviewDecision[];

export const DOCUMENT_ORDERS = [
  'received_at_desc',
  'received_at_asc',
  'updated_at_desc',
] as const satisfies readonly DocumentOrder[];

// Codes inside the data of trainee requests and customer e-mails. The schema types them
// as `String` (a value outside the list is kept as written and reported by a rule), so
// they are not GraphQL enums; the lists mirror the backend's StrEnums
// (`domain/types/trainee_request.py` RequestKind, `customer_email.py` EmailCategory and
// Urgency). Each value has a label in the `contract` namespace (`recordCodes.*`).

export const REQUEST_KINDS = ['access_extension', 'certificate_duplicate', 'fee_refund', 'date_change', 'other'] as const;
export const EMAIL_CATEGORIES = ['enrolment', 'payments', 'platform', 'certificates', 'complaint', 'other'] as const;
export const URGENCIES = ['low', 'normal', 'high'] as const;

/** The code lists of record data by their key in `recordCodes.*`. */
export const RECORD_CODES = {
  requestKind: REQUEST_KINDS,
  emailCategory: EMAIL_CATEGORIES,
  urgency: URGENCIES,
} as const;
export type RecordCodeFamily = keyof typeof RECORD_CODES;

/** Every enum of schema.graphql by name, for the contract and translation tests. */
export const SCHEMA_ENUMS = {
  DocumentStatus: DOCUMENT_STATUSES,
  Stage: STAGES,
  StageOutcome: STAGE_OUTCOMES,
  DocType: DOC_TYPES,
  Department: DEPARTMENTS,
  ContentKind: CONTENT_KINDS,
  FieldState: FIELD_STATES,
  FieldStateBasis: FIELD_STATE_BASES,
  UserRole: USER_ROLES,
  FindingCode: FINDING_CODES,
  FindingKind: FINDING_KINDS,
  StageErrorCode: STAGE_ERROR_CODES,
  RejectionReason: REJECTION_REASONS,
  DocumentAction: DOCUMENT_ACTIONS,
  ReviewAction: REVIEW_ACTIONS,
  ReviewDecision: REVIEW_DECISIONS,
  DocumentOrder: DOCUMENT_ORDERS,
} as const;
