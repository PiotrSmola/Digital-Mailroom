// The in-memory "backend" behind the mock handlers: documents (from the contract
// fixtures), the session, the review actions with their state rules (docs/api/README.md,
// "Roles and department scope" and openapi.yaml) and a tiny simulated pipeline that moves
// uploaded, retried and reclassified documents on with timed status changes. Every change
// is announced to subscribers, which is what the mocked WebSocket sends on.
import { DEPARTMENT_OF_TYPE, type Stage } from '../api/enums';
import type { DocumentData, Finding, Invoice, ReviewAction, ReviewHistoryEntry, ReviewHistoryPage, StageRun } from '../api/generated/schema';
import type {
  ActionResult,
  ApproveRequest,
  ErrorBody,
  ErrorCode,
  ErrorDetails,
  InvoiceInput,
  ReclassifyRequest,
  RejectRequest,
  RetryRequest,
  ReviewAssignmentRequest,
  RuleFinding,
  User,
  ValidateRequest,
  ValidationResult,
} from '../api/types';
import { computeActions, isProcessing, isStuck, STAGE_OF_PROCESSING_STATUS } from './actions';
import { fixtureDocuments, MOCK_PASSWORD, MOCK_USERS, type DocumentRecord } from './fixtures';
import { isValidNip, isValidNrb, validateInvoice } from './rules';
import { assignedElsewhere, assigneeOptions, canSee, reviewPending, visibleAssignee } from './scope';
import { validateInvoiceInput } from './validate';

export { computeActions } from './actions';

/** An error answer of the mock "server": HTTP status plus the contract's error body. */
export class MockApiError extends Error {
  readonly status: number;
  readonly body: ErrorBody;
  /** Extra response headers (`Retry-After` on 429). */
  readonly headers: Record<string, string>;

  constructor(
    status: number,
    code: ErrorCode,
    details?: ErrorDetails,
    extra?: { id?: string; headers?: Record<string, string> },
  ) {
    super(code);
    this.status = status;
    this.body = { code, ...(details ? { details } : {}), ...(extra?.id ? { id: extra.id } : {}) };
    this.headers = extra?.headers ?? {};
  }
}

/** What subscribers (the mocked WebSocket) hear about. */
export interface DocumentChange {
  kind: 'created' | 'changed';
  /** Scope-relevant facts before the change (null for a new document). */
  before: Pick<DocumentRecord, 'department' | 'uploadedBy'> | null;
  after: DocumentRecord;
  at: string;
}

export interface MockDbOptions {
  /**
   * Delay between simulated pipeline steps in ms, or `manual`: steps wait for
   * `runPendingSteps()` (tests).
   */
  stepDelay?: number | 'manual';
  /** Artificial latency of every handler in ms (0 in tests). */
  latency?: number;
  /** Keeps the signed-in user across page reloads (the cookie's job on a real server). */
  persistSession?: boolean;
  /** The clock (stuck documents, timestamps); tests may pin it. */
  now?: () => Date;
}

export const MAX_UPLOAD_BYTES = 10 * 1024 * 1024;
/** Sign-in rate limit (openapi.yaml, login): failed attempts per e-mail in the window. */
export const LOGIN_ATTEMPTS = 5;
export const LOGIN_WINDOW_MS = 15 * 60 * 1000;
const SESSION_STORAGE_KEY = 'dm.mock.session';

/** The status a stage takes as input (where retry puts a document back). */
const INPUT_STATUS: Record<Stage, DocumentRecord['status']> = {
  text: 'RECEIVED',
  classify: 'TEXT_READY',
  extract: 'CLASSIFIED',
  validate: 'EXTRACTED',
  export: 'APPROVED',
};

const CONTENT_TYPES: Record<string, string> = {
  pdf: 'application/pdf',
  jpg: 'image/jpeg',
  jpeg: 'image/jpeg',
  png: 'image/png',
  xml: 'application/xml',
  eml: 'message/rfc822',
};

function iso(date: Date): string {
  return date.toISOString();
}

/** The Europe/Warsaw calendar day of an instant (`YYYY-MM-DD`). */
export function warsawDate(date: Date): string {
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Europe/Warsaw',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(date);
}

/** `Document.summary` as the backend builds it per type (`api/graphql/types.py`). */
export function summaryOf(data: DocumentData | null | undefined): DocumentRecord['summary'] {
  if (!data) return null;
  if ('fullName' in data) {
    return { reference: data.traineeNumber, counterpartyName: data.fullName, counterpartyNip: null, totalGross: null, currency: null, issueDate: data.requestDate ?? null };
  }
  if ('sender' in data) {
    return { reference: data.subject ?? null, counterpartyName: data.sender, counterpartyNip: null, totalGross: null, currency: null, issueDate: null };
  }
  return {
    reference: data.number,
    counterpartyName: data.seller.name,
    counterpartyNip: data.seller.nip,
    totalGross: data.totalGross,
    currency: data.currency,
    issueDate: data.issueDate,
  };
}

/** Leaf paths of an invoice (`lines[0].netValue`) with their values. */
function leaves(value: unknown, prefix = '', out = new Map<string, unknown>()): Map<string, unknown> {
  if (Array.isArray(value)) {
    value.forEach((item, index) => leaves(item, `${prefix}[${String(index)}]`, out));
  } else if (value !== null && typeof value === 'object') {
    for (const [key, child] of Object.entries(value)) {
      if (key === '__typename') continue;
      leaves(child, prefix ? `${prefix}.${key}` : key, out);
    }
  } else {
    out.set(prefix, value);
  }
  return out;
}

/** `Review.correctedFields`: leaf paths whose approved value differs from the extracted one. */
export function correctedFields(extracted: unknown, final: unknown): string[] {
  const before = leaves(extracted);
  const after = leaves(final);
  const paths = new Set([...before.keys(), ...after.keys()]);
  return [...paths].filter((path) => (before.get(path) ?? null) !== (after.get(path) ?? null)).sort();
}

/** A decimal string's sign, integer digits and fraction digits without trailing zeros. */
function decimalParts(value: string): { negative: boolean; whole: string; fraction: string } {
  const negative = value.startsWith('-');
  const [whole = '0', fraction = ''] = value.replace('-', '').split('.');
  return { negative, whole, fraction: fraction.replace(/0+$/, '') };
}

function signed(negative: boolean, whole: string, fraction: string): string {
  const zero = /^0*$/.test(whole) && /^0*$/.test(fraction);
  return `${negative && !zero ? '-' : ''}${whole}${fraction ? `.${fraction}` : ''}`;
}

/** The backend's canonical Decimal spellings (`domain/types/invoice.py`): amounts with exactly 2 places. */
export function canonicalMoney(value: string): string {
  const { negative, whole, fraction } = decimalParts(value);
  return signed(negative, whole, fraction.padEnd(2, '0'));
}

/** Unit prices with at least 2 places (`150` -> `150.00`, `0.125` stays). */
export function canonicalUnitPrice(value: string): string {
  const { negative, whole, fraction } = decimalParts(value);
  return signed(negative, whole, fraction.padEnd(2, '0'));
}

/** Quantities without trailing zeros (`3.00` -> `3`, `1.50` -> `1.5`). */
export function canonicalQuantity(value: string): string {
  const { negative, whole, fraction } = decimalParts(value);
  return signed(negative, whole, fraction);
}

const orNull = <T, R>(value: T | null | undefined, convert: (value: T) => R): R | null =>
  value === null || value === undefined ? null : convert(value);

/**
 * The request invoice as the GraphQL `Invoice`, as the backend stores it: defaults applied,
 * absent optionals null, decimals in their canonical spelling.
 */
function toInvoice(input: InvoiceInput): Invoice {
  const party = (p: typeof input.seller) => ({
    name: p.name,
    nip: p.nip,
    addressLine1: p.addressLine1,
    addressLine2: p.addressLine2 ?? null,
    countryCode: p.countryCode ?? 'PL',
  });
  return {
    __typename: 'Invoice',
    number: input.number,
    issueDate: input.issueDate,
    saleDate: input.saleDate,
    placeOfIssue: input.placeOfIssue ?? null,
    currency: input.currency ?? 'PLN',
    seller: party(input.seller),
    buyer: party(input.buyer),
    lines: input.lines.map((line) => ({
      position: line.position,
      name: line.name,
      unit: line.unit ?? null,
      quantity: orNull(line.quantity, canonicalQuantity),
      unitNetPrice: orNull(line.unitNetPrice, canonicalUnitPrice),
      netValue: canonicalMoney(line.netValue),
      vatRate: line.vatRate,
    })),
    rateTotals: input.rateTotals.map((total) => ({
      rate: total.rate,
      net: canonicalMoney(total.net),
      vat: canonicalMoney(total.vat),
    })),
    totalNet: canonicalMoney(input.totalNet),
    totalVat: canonicalMoney(input.totalVat),
    totalGross: canonicalMoney(input.totalGross),
    payment: {
      dueDate: input.payment.dueDate ?? null,
      form: input.payment.form ?? null,
      bankAccount: input.payment.bankAccount ?? null,
      paid: input.payment.paid ?? false,
      paymentDate: input.payment.paymentDate ?? null,
    },
    exemptionBasis: input.exemptionBasis ?? null,
  };
}

function readStoredSession(): string | null {
  try {
    return window.localStorage.getItem(SESSION_STORAGE_KEY);
  } catch {
    return null;
  }
}

function writeStoredSession(userId: string | null): void {
  try {
    if (userId) window.localStorage.setItem(SESSION_STORAGE_KEY, userId);
    else window.localStorage.removeItem(SESSION_STORAGE_KEY);
  } catch {
    // Not persisted: the mock session then lasts until the page is reloaded.
  }
}

type Step = () => void;

export class MockDb {
  readonly options: Required<MockDbOptions>;
  private documents: DocumentRecord[] = [];
  private readonly history = new Map<string, ReviewHistoryEntry[]>();
  private sessionUserId: string | null = null;
  private readonly listeners = new Set<(change: DocumentChange) => void>();
  private readonly pendingSteps = new Map<string, Step>();
  private readonly timers = new Map<string, ReturnType<typeof setTimeout>>();
  private nextStageRunId = 9000;
  /** Failed sign-in attempts per e-mail (times in ms), for the rate limit. */
  private readonly failedLogins = new Map<string, number[]>();

  constructor(options: MockDbOptions = {}) {
    this.options = {
      stepDelay: options.stepDelay ?? 1500,
      latency: options.latency ?? 0,
      persistSession: options.persistSession ?? false,
      now: options.now ?? (() => new Date()),
    };
    this.reset();
  }

  /** The mock's current time. */
  now(): Date {
    return this.options.now();
  }

  /** Back to the fixtures, signed out (or the persisted session), nothing pending. */
  reset(): void {
    for (const timer of this.timers.values()) clearTimeout(timer);
    this.timers.clear();
    this.pendingSteps.clear();
    this.failedLogins.clear();
    this.history.clear();
    this.documents = fixtureDocuments();
    this.sessionUserId = this.options.persistSession ? readStoredSession() : null;
    if (!this.currentUser()) this.sessionUserId = null;
  }

  // ------------------------------------------------------------------- session

  currentUser(): User | null {
    return MOCK_USERS.find((user) => user.id === this.sessionUserId) ?? null;
  }

  /** The signed-in user, or 401 `not_authenticated`. */
  requireUser(): User {
    const user = this.currentUser();
    if (!user) throw new MockApiError(401, 'not_authenticated');
    return user;
  }

  /**
   * After `LOGIN_ATTEMPTS` failures for one e-mail within `LOGIN_WINDOW_MS`, every
   * attempt is `429 too_many_requests` until the oldest of them leaves the window.
   */
  login(email: string, password: string): User {
    const key = email.trim().toLowerCase();
    const now = this.now().getTime();
    const recent = (this.failedLogins.get(key) ?? []).filter((at) => now - at < LOGIN_WINDOW_MS);
    if (recent.length >= LOGIN_ATTEMPTS) {
      const retryAfter = Math.max(1, Math.ceil(((recent[0] ?? now) + LOGIN_WINDOW_MS - now) / 1000));
      throw new MockApiError(429, 'too_many_requests', { retryAfter }, { headers: { 'Retry-After': String(retryAfter) } });
    }
    const user = MOCK_USERS.find((candidate) => candidate.email === key);
    if (!user || password !== MOCK_PASSWORD) {
      this.failedLogins.set(key, [...recent, now]);
      throw new MockApiError(401, 'invalid_credentials');
    }
    this.failedLogins.delete(key);
    this.signInAs(user);
    return user;
  }

  /** Test helper: a session without going through the login form. */
  signInAs(user: User | null): void {
    this.sessionUserId = user?.id ?? null;
    if (this.options.persistSession) writeStoredSession(this.sessionUserId);
  }

  logout(): void {
    this.signInAs(null);
  }

  // --------------------------------------------------------------- documents

  all(): readonly DocumentRecord[] {
    return this.documents;
  }

  find(id: string): DocumentRecord | undefined {
    return this.documents.find((document) => document.id === id);
  }

  /** A document `user` may see, or 404 `document_not_found` (missing and out of scope alike). */
  findVisible(user: User, id: string): DocumentRecord {
    const document = this.find(id);
    if (!document || !canSee(user, document)) throw new MockApiError(404, 'document_not_found');
    return document;
  }

  subscribe(listener: (change: DocumentChange) => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  private emit(change: DocumentChange): void {
    for (const listener of [...this.listeners]) listener(change);
  }

  /** Applies `mutate`, bumps the version and announces the change. */
  private update(document: DocumentRecord, mutate: (document: DocumentRecord) => void): DocumentRecord {
    const before = { department: document.department, uploadedBy: document.uploadedBy };
    mutate(document);
    const now = this.now();
    document.version += 1;
    document.updatedAt = iso(now);
    // The admin's view, as in the fixtures; GraphQL computes them per user (scope.ts).
    document.availableActions = computeActions(document, 'admin', now);
    document.summary = summaryOf(document.final ?? document.extracted);
    this.emit({ kind: 'changed', before, after: document, at: document.updatedAt });
    return document;
  }

  /**
   * Applies an assignment change (contract D3): only `assignmentVersion` moves; `version`
   * and `updatedAt` stay, and the event carries the unchanged status and version.
   */
  private updateAssignment(document: DocumentRecord, mutate: (document: DocumentRecord) => void): DocumentRecord {
    const before = { department: document.department, uploadedBy: document.uploadedBy };
    mutate(document);
    document.assignmentVersion += 1;
    this.emit({ kind: 'changed', before, after: document, at: iso(this.now()) });
    return document;
  }

  private stageRun(stage: Stage, startedAt: Date, durationMs: number, model: string | null = null): StageRun {
    this.nextStageRunId += 1;
    return {
      id: String(this.nextStageRunId),
      stage,
      attempt: 1,
      outcome: 'ok',
      startedAt: iso(startedAt),
      finishedAt: iso(new Date(startedAt.getTime() + durationMs)),
      durationMs,
      errorCode: null,
      errorMessage: null,
      model,
      correlationId: null,
    };
  }

  private checkVersion(document: DocumentRecord, version: unknown): void {
    if (version === undefined) return;
    if (typeof version !== 'number' || !Number.isInteger(version) || version < 1) {
      throw new MockApiError(422, 'invalid_request', { errors: [{ path: 'version', type: 'int_type' }] });
    }
    if (version !== document.version) {
      throw new MockApiError(409, 'document_version_conflict', {
        status: document.status,
        version: document.version,
      });
    }
  }

  private result(document: DocumentRecord, resumedStage: Stage | null): ActionResult {
    return {
      id: document.id,
      status: document.status,
      version: document.version,
      assignmentVersion: document.assignmentVersion,
      department: document.department ?? null,
      resumedStage,
    };
  }

  // ------------------------------------------------------------------ upload

  upload(
    user: User,
    file: { name: string; type: string; size: number; sha256: string },
  ): DocumentRecord {
    if (file.size === 0) throw new MockApiError(400, 'empty_file');
    if (file.size > MAX_UPLOAD_BYTES) {
      throw new MockApiError(413, 'file_too_large', { maxBytes: MAX_UPLOAD_BYTES });
    }
    const extension = file.name.split('.').pop()?.toLowerCase() ?? '';
    const contentType = CONTENT_TYPES[extension];
    if (!contentType) throw new MockApiError(415, 'unsupported_file_type');
    // The same bytes are a duplicate for good, whatever the status (REJECTED too).
    const existing = this.documents.find((document) => document.file.sha256 === file.sha256);
    if (existing) throw new MockApiError(409, 'duplicate_document', undefined, { id: existing.id });

    const now = this.now();
    const id = crypto.randomUUID();
    const document: DocumentRecord = {
      id,
      version: 1,
      assignmentVersion: 1,
      status: 'RECEIVED',
      docType: null,
      department: null,
      contentKind: null,
      file: {
        filename: file.name,
        contentType,
        sizeBytes: file.size,
        sha256: file.sha256,
        url: `/api/documents/${id}/file`,
        downloadUrl: `/api/documents/${id}/file?download=1`,
      },
      pages: [],
      receivedAt: iso(now),
      updatedAt: iso(now),
      referenceDate: warsawDate(now),
      uploadedBy: user,
      summary: null,
      extracted: null,
      final: null,
      findings: [],
      fieldStates: [],
      finalFindings: [],
      finalFieldStates: [],
      stageRuns: [],
      failure: null,
      review: null,
      availableActions: [],
    };
    this.documents.unshift(document);
    this.emit({ kind: 'created', before: null, after: document, at: document.receivedAt });
    this.schedule(document.id);
    return document;
  }

  // ----------------------------------------------------------------- actions

  /** `reviewHistory(documentId, beforeSequence)`: newest first, pages of 20 by `sequence`. */
  reviewHistory(user: User, id: string, before?: number | null): ReviewHistoryPage {
    const document = this.find(id);
    const history = document && canSee(user, document) ? this.history.get(id) ?? [] : [];
    const entries = history.filter((entry) => before == null || entry.sequence < before).slice(0, 21);
    return { entries: entries.slice(0, 20), nextBeforeSequence: entries.length > 20 ? entries[19]?.sequence ?? null : null };
  }

  /** What the journal compares before and after an action (README, "Review history"). */
  private journalView(doc: DocumentRecord, action: ReviewAction) {
    return {
      status: doc.status, docType: doc.docType, department: doc.department,
      assignee: { id: doc.reviewAssignment?.assignee?.id, displayName: doc.reviewAssignment?.assignee?.displayName },
      dueOn: doc.reviewAssignment?.dueOn,
      reason: doc.review?.rejectionReason, note: doc.review?.note,
      invoice: action === 'approve' && doc.docType === 'invoice' ? doc.final ?? doc.extracted : null,
    };
  }

  /** Writes a journal entry with the leaves that differ between two views. */
  private journal(document: DocumentRecord, user: User, action: ReviewAction, before: Map<string, unknown>, after: Map<string, unknown>, at: string): void {
    const value = (item: unknown) => typeof item === 'string' || typeof item === 'number' || typeof item === 'boolean' ? String(item) : null;
    const changes = [...new Set([...before.keys(), ...after.keys()])]
      .filter((path) => (before.get(path) ?? null) !== (after.get(path) ?? null))
      .map((path) => ({ path, before: value(before.get(path)), after: value(after.get(path)) }));
    const entries = this.history.get(document.id) ?? [];
    const sequence = (entries[0]?.sequence ?? 0) + 1;
    entries.unshift({ sequence, version: document.version, actorName: user.displayName, action, at, changes });
    this.history.set(document.id, entries);
  }

  private reviewUpdate(document: DocumentRecord, user: User, action: ReviewAction, mutate: (doc: DocumentRecord) => void, stage?: Stage): void {
    const assignment = { assignee: document.reviewAssignment?.assignee ?? null, dueOn: document.reviewAssignment?.dueOn ?? null };
    const before = leaves(this.journalView(document, action));
    this.update(document, (doc) => {
      mutate(doc);
      // A move to another department cleared the assignment (D5): its own counter moves too.
      if ((doc.reviewAssignment?.assignee ?? null) !== assignment.assignee || (doc.reviewAssignment?.dueOn ?? null) !== assignment.dueOn) {
        doc.assignmentVersion += 1;
      }
    });
    const after = leaves({ ...this.journalView(document, action), stage });
    this.journal(document, user, action, before, after, document.updatedAt);
  }

  /**
   * The decision endpoints refuse a reviewer while another reviewer holds the pending
   * review (`403 review_assigned_elsewhere`, contract D4); admins and the assignee act.
   */
  private requireNotAssignedElsewhere(user: User, document: DocumentRecord): void {
    if (assignedElsewhere(user, document)) throw new MockApiError(403, 'review_assigned_elsewhere');
  }

  /** NEEDS_REVIEW and a known type, or the 409 the contract gives (approve, validate). */
  private requireReviewable(document: DocumentRecord): void {
    if (document.status !== 'NEEDS_REVIEW') {
      throw new MockApiError(409, 'document_not_reviewable', { status: document.status });
    }
    if (document.docType === 'unknown' || !document.docType) {
      throw new MockApiError(409, 'document_type_required');
    }
  }

  /** Corrected invoice data: only invoices have a schema (422 otherwise), checked by the model. */
  private correctedInvoice(document: DocumentRecord, data: unknown): Invoice {
    if (document.docType !== 'invoice') throw new MockApiError(422, 'document_data_not_supported');
    const errors = validateInvoiceInput(data);
    if (errors.length) throw new MockApiError(422, 'invalid_document_data', { errors });
    return toInvoice(data as InvoiceInput);
  }

  /** The rules on `invoice` as the validate stage runs them for `document`. */
  private rulesFor(document: DocumentRecord, invoice: Invoice, additionalFindings: readonly RuleFinding[] = []): ValidationResult {
    const duplicates = this.documents
      .filter((other) => other.id !== document.id && other.status !== 'REJECTED' && other.docType === 'invoice')
      .filter((other) => {
        const data = other.final ?? other.extracted;
        return data && 'number' in data && data.seller.nip === invoice.seller.nip && data.number === invoice.number;
      })
      .map((other) => other.id);
    return validateInvoice(invoice, { referenceDate: document.referenceDate, duplicates, additionalFindings });
  }

  /** `POST /validate`: the rule results for corrected data; nothing changes. */
  validate(user: User, id: string, request: ValidateRequest): ValidationResult {
    const document = this.findVisible(user, id);
    this.requireReviewable(document);
    const invoice = this.correctedInvoice(document, request.data);
    return this.rulesFor(document, invoice, this.supplierFindings(document, invoice));
  }

  /**
   * The seller and account findings of `invoice` (`review/bank_history.py`): its history
   * is every other approved invoice (`APPROVED`/`EXPORTED`, automatically or by a person:
   * trust on first use). In order: the account against the seller's own history
   * (`new_supplier_account` passed, or `bank_account_changed`), the account on another
   * NIP's invoices (`bank_account_other_seller`), the name under another NIP
   * (`seller_name_other_nip`).
   */
  private supplierFindings(document: DocumentRecord, invoice: Invoice): RuleFinding[] {
    const nip = invoice.seller.nip;
    if (!isValidNip(nip)) return [];
    const approved = this.documents.flatMap((other) =>
      other.id !== document.id && (other.status === 'APPROVED' || other.status === 'EXPORTED') && other.final && 'number' in other.final
        ? [other.final]
        : [],
    );
    const finding = (code: RuleFinding['code'], passed: boolean, field: string, params: Record<string, string>): RuleFinding => ({
      code, stage: 'validate', kind: null, passed, field, params,
    });
    const findings: RuleFinding[] = [];
    const account = invoice.payment.bankAccount;
    if (account && isValidNrb(account)) {
      const known = [...new Set(approved.filter((other) => other.seller.nip === nip).flatMap((other) => {
        const previous = other.payment.bankAccount;
        return previous && isValidNrb(previous) ? [previous] : [];
      }))].sort();
      if (known.length === 0) {
        findings.push(finding('new_supplier_account', true, 'payment.bankAccount', { account }));
      } else if (!known.includes(account)) {
        findings.push(finding('bank_account_changed', false, 'payment.bankAccount', { account, known_accounts: known.join(',') }));
      }
      const others = [...new Set(approved.filter((other) => other.seller.nip !== nip && other.payment.bankAccount === account).map((other) => other.seller.nip))].sort();
      if (others.length) findings.push(finding('bank_account_other_seller', false, 'payment.bankAccount', { account, known_nips: others.join(',') }));
    }
    const key = sellerNameKey(invoice.seller.name);
    const namesakes = key
      ? [...new Set(approved.filter((other) => other.seller.nip !== nip && sellerNameKey(other.seller.name) === key).map((other) => other.seller.nip))].sort()
      : [];
    if (namesakes.length) findings.push(finding('seller_name_other_nip', false, 'seller.nip', { name: invoice.seller.name, known_nips: namesakes.join(',') }));
    return findings;
  }

  approve(user: User, id: string, request: ApproveRequest): ActionResult {
    const document = this.findVisible(user, id);
    this.requireNotAssignedElsewhere(user, document);
    this.checkVersion(document, request.version);
    this.requireReviewable(document);
    let final: Invoice | null;
    let rules: ValidationResult = { findings: [], fieldStates: [] };
    if (request.data === undefined) {
      if (document.docType === 'invoice') {
        if (!document.extracted || !('number' in document.extracted)) throw new MockApiError(422, 'document_data_required');
        final = structuredClone(document.extracted);
      } else {
        // No data schema for the other types until stage 6: approved without data.
        final = null;
      }
    } else {
      final = this.correctedInvoice(document, request.data);
      // The rules run again on what the person approved, with the supplier-account check:
      // the same result `POST /validate` gave. Failures do not block.
      rules = this.rulesFor(document, final, this.supplierFindings(document, final));
    }
    this.reviewUpdate(document, user, 'approve', (doc) => {
      doc.status = 'APPROVED';
      doc.final = final;
      doc.finalFindings = rules.findings;
      doc.finalFieldStates = rules.fieldStates;
      doc.review = {
        decision: 'approved',
        reviewer: user,
        reviewedAt: iso(this.now()),
        rejectionReason: null,
        note: null,
        correctedFields: doc.extracted && final ? correctedFields(doc.extracted, final) : [],
      };
    });
    return this.result(document, null);
  }

  reject(user: User, id: string, request: RejectRequest): ActionResult {
    const document = this.findVisible(user, id);
    this.requireNotAssignedElsewhere(user, document);
    this.checkVersion(document, request.version);
    if (document.status !== 'NEEDS_REVIEW' && document.status !== 'FAILED') {
      throw new MockApiError(409, 'document_not_rejectable', { status: document.status });
    }
    const note = request.note?.replace(/\s+/g, ' ').trim() ?? '';
    if (request.reason === 'other' && !note) throw new MockApiError(422, 'note_required');
    this.reviewUpdate(document, user, 'reject', (doc) => {
      doc.status = 'REJECTED';
      doc.failure = null;
      doc.review = {
        decision: 'rejected',
        reviewer: user,
        reviewedAt: iso(this.now()),
        rejectionReason: request.reason,
        note: note || null,
        correctedFields: [],
      };
    });
    return this.result(document, null);
  }

  /**
   * FAILED: resume at the failed stage. A processing status: only an admin, only when
   * stuck (unchanged for 15 minutes), and the status's stage is queued again with the
   * status unchanged (`document_not_stuck` otherwise).
   */
  retry(user: User, id: string, request: RetryRequest): ActionResult {
    const document = this.findVisible(user, id);
    this.requireNotAssignedElsewhere(user, document);
    this.checkVersion(document, request.version);
    if (isProcessing(document.status)) {
      if (user.role !== 'admin' || !isStuck(document, this.now())) {
        throw new MockApiError(409, 'document_not_stuck', { status: document.status });
      }
      const queued = STAGE_OF_PROCESSING_STATUS[document.status];
      this.reviewUpdate(document, user, 'retry', () => { /* Status stays the same. */ }, queued);
      this.schedule(document.id);
      return this.result(document, queued);
    }
    if (document.status !== 'FAILED' || !document.failure) {
      throw new MockApiError(409, 'document_not_retryable', { status: document.status });
    }
    const stage = document.failure.stage;
    this.reviewUpdate(document, user, 'retry', (doc) => {
      doc.status = INPUT_STATUS[stage];
      doc.failure = null;
    }, stage);
    this.schedule(document.id);
    return this.result(document, stage);
  }

  /**
   * `POST /assignment` (contract D3): its own counter, `assignmentVersion`
   * (`409 assignment_version_conflict`); a change moves only that counter, a no-op writes
   * and announces nothing. A reviewer takes an unassigned review, changes the due date of
   * their own or releases it; an admin assigns anyone who can see the document.
   */
  assignReview(user: User, id: string, request: ReviewAssignmentRequest): ActionResult {
    const document = this.findVisible(user, id);
    if (!reviewPending(document)) {
      throw new MockApiError(409, 'document_not_reviewable', { status: document.status });
    }
    if (request.assignmentVersion !== document.assignmentVersion) {
      throw new MockApiError(409, 'assignment_version_conflict', { assignmentVersion: document.assignmentVersion });
    }
    const owner = visibleAssignee(document);
    if (user.role !== 'admin' && ((owner && owner.id !== user.id) || (!owner && !request.assigneeId))) {
      throw new MockApiError(403, 'forbidden');
    }
    if (user.role !== 'admin' && request.assigneeId && request.assigneeId !== user.id) {
      throw new MockApiError(422, 'invalid_review_assignee');
    }
    const options = assigneeOptions(user, document) ?? [];
    const assignee = options.find((option) => option.id === request.assigneeId) ?? null;
    if (request.assigneeId && !assignee) throw new MockApiError(422, 'invalid_review_assignee');
    if ((owner?.id ?? null) === (assignee?.id ?? null) && (document.reviewAssignment?.dueOn ?? null) === request.dueOn) {
      return this.result(document, null);
    }
    const before = leaves(this.journalView(document, 'assign'));
    this.updateAssignment(document, (doc) => {
      doc.reviewAssignment = { pending: true, assignee, dueOn: request.dueOn, overdue: false };
    });
    const after = leaves(this.journalView(document, 'assign'));
    this.journal(document, user, 'assign', before, after, iso(this.now()));
    return this.result(document, null);
  }

  reclassify(user: User, id: string, request: ReclassifyRequest): ActionResult {
    const document = this.findVisible(user, id);
    this.requireNotAssignedElsewhere(user, document);
    this.checkVersion(document, request.version);
    if (document.status !== 'NEEDS_REVIEW') {
      throw new MockApiError(409, 'document_not_reclassifiable', { status: document.status });
    }
    this.reviewUpdate(document, user, 'reclassify', (doc) => {
      doc.docType = request.docType;
      // Into another department: the assignee and the due date go (D5).
      if (doc.reviewAssignment && doc.department !== DEPARTMENT_OF_TYPE[request.docType]) {
        doc.reviewAssignment = { ...doc.reviewAssignment, assignee: null, dueOn: null };
      }
      doc.department = DEPARTMENT_OF_TYPE[request.docType];
      doc.status = 'CLASSIFIED';
      doc.extracted = null;
      doc.final = null;
      doc.fieldStates = [];
      doc.finalFindings = [];
      doc.finalFieldStates = [];
      doc.findings = doc.findings.filter((finding) => finding.stage === 'text');
    });
    this.schedule(document.id);
    return this.result(document, 'extract');
  }

  // ---------------------------------------------------------- the pipeline

  /** The next simulated stage for a document still in processing, or null when it rests. */
  private nextStep(document: DocumentRecord): Step | null {
    const startedAt = this.now();
    switch (document.status) {
      case 'RECEIVED':
        return () =>
          this.update(document, (doc) => {
            const type = doc.file.contentType;
            doc.status = 'TEXT_READY';
            doc.contentKind =
              type === 'application/xml'
                ? 'xml'
                : type === 'message/rfc822'
                  ? 'email'
                  : type === 'application/pdf'
                    ? 'text'
                    : 'image';
            if (type === 'application/pdf' || type.startsWith('image/')) {
              doc.pages = [{ number: 1, url: `/api/documents/${doc.id}/pages/1.png` }];
            }
            doc.stageRuns.push(this.stageRun('text', startedAt, 240));
          });
      case 'TEXT_READY':
        // The `fake` model does not know uploaded files: a person picks the type.
        return () =>
          this.update(document, (doc) => {
            doc.status = 'NEEDS_REVIEW';
            doc.docType = 'unknown';
            doc.department = null;
            doc.findings = [reviewFinding('fake_provider_unknown_file', 'classify')];
            doc.stageRuns.push(this.stageRun('classify', startedAt, 18, 'fake'));
          });
      case 'CLASSIFIED':
        return () =>
          this.update(document, (doc) => {
            const type = doc.docType ?? 'unknown';
            doc.status = 'NEEDS_REVIEW';
            doc.findings = [
              ...doc.findings,
              type === 'invoice'
                ? reviewFinding('fake_provider_unknown_file', 'extract')
                : reviewFinding('no_extractor_for_type', 'extract', { doc_type: type }),
            ];
            doc.stageRuns.push(this.stageRun('extract', startedAt, 35, 'fake'));
          });
      case 'EXTRACTED':
        return () =>
          this.update(document, (doc) => {
            doc.status = 'NEEDS_REVIEW';
            if (doc.extracted && 'number' in doc.extracted) {
              const supplier = this.supplierFindings(doc, doc.extracted);
              doc.findings = [...doc.findings.filter((finding) => !SUPPLIER_CODES.has(finding.code)), ...supplier];
            }
            doc.stageRuns.push(this.stageRun('validate', startedAt, 30));
          });
      default:
        return null;
    }
  }

  private schedule(id: string): void {
    const document = this.find(id);
    if (!document) return;
    const step = this.nextStep(document);
    if (!step) return;
    const run = () => {
      this.pendingSteps.delete(id);
      this.timers.delete(id);
      step();
      this.schedule(id);
    };
    if (this.options.stepDelay === 'manual') {
      this.pendingSteps.set(id, run);
    } else {
      clearTimeout(this.timers.get(id));
      this.timers.set(id, setTimeout(run, this.options.stepDelay));
    }
  }

  /** Manual mode: runs one step of every waiting document; returns how many ran. */
  runPendingSteps(): number {
    const steps = [...this.pendingSteps.values()];
    for (const step of steps) step();
    return steps.length;
  }

  /** Manual mode: runs steps until every document rests. */
  settle(): void {
    for (let i = 0; i < 20 && this.runPendingSteps() > 0; i++) {
      // each round advances every waiting document by one stage
    }
  }
}

/** The findings of the seller and account history (`supplierFindings`). */
export const SUPPLIER_CODES: ReadonlySet<string> = new Set(['new_supplier_account', 'bank_account_changed', 'bank_account_other_seller', 'seller_name_other_nip']);

/**
 * A seller's name as compared across invoices (`review/bank_history.py` seller_name_key):
 * case, diacritics (`ł` too), punctuation and spacing folded, and the spellings of a
 * Polish legal form made one.
 */
export function sellerNameKey(name: string): string {
  const folded = name.toLowerCase().replaceAll('ł', 'l').normalize('NFKD').replace(/\p{M}/gu, '');
  // Letters and digits stay; everything else (punctuation, "_", spaces) becomes one space.
  let text = ` ${folded.replace(/[^\p{L}\p{N}]+/gu, ' ').trim()} `;
  const forms: [string, string][] = [
    ['spolka z ograniczona odpowiedzialnoscia|sp ?z ?o ?o', 'sp_z_o_o'],
    ['prosta spolka akcyjna|p ?s ?a', 'p_s_a'],
    ['spolka komandytowo akcyjna|s ?k ?a|sp k ?a', 's_k_a'],
    ['spolka akcyjna|s ?a', 's_a'],
    ['spolka komandytowa|sp ?k', 'sp_k'],
    ['spolka jawna|sp ?j', 'sp_j'],
    ['spolka partnerska|sp ?p', 'sp_p'],
    ['spolka cywilna|s ?c', 's_c'],
  ];
  for (const [spellings, form] of forms) text = text.replace(new RegExp(`(?<= )(?:${spellings})(?= )`, 'g'), form);
  return text.trim().split(/\s+/u).filter(Boolean).join(' ');
}

function reviewFinding(code: Finding['code'], stage: Stage, params: Record<string, string> = {}): Finding {
  return { code, kind: null, field: null, passed: false, params, stage };
}
