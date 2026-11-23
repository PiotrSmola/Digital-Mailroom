// The in-memory "backend" behind the mock handlers: documents (from the contract
// fixtures), the session, the review actions with their state rules (docs/api/README.md,
// "Roles and department scope" and openapi.yaml) and a tiny simulated pipeline that moves
// uploaded, retried and reclassified documents on with timed status changes. Every change
// is announced to subscribers, which is what the mocked WebSocket sends on.
import { DEPARTMENT_OF_TYPE, type DocumentAction, type Stage } from '../api/enums';
import type { Finding, Invoice, StageRun } from '../api/generated/schema';
import type {
  ActionResult,
  ApproveRequest,
  ErrorBody,
  ErrorCode,
  ErrorDetails,
  ReclassifyRequest,
  RejectRequest,
  RetryRequest,
  User,
} from '../api/types';
import { fixtureDocuments, MOCK_PASSWORD, MOCK_USERS, type DocumentRecord } from './fixtures';
import { canSee } from './scope';
import { validateInvoiceInput } from './validate';

/** An error answer of the mock "server": HTTP status plus the contract's error body. */
export class MockApiError extends Error {
  readonly status: number;
  readonly body: ErrorBody;

  constructor(status: number, code: ErrorCode, details?: ErrorDetails, extra?: { id?: string }) {
    super(code);
    this.status = status;
    this.body = { code, ...(details ? { details } : {}), ...(extra?.id ? { id: extra.id } : {}) };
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
}

export const MAX_UPLOAD_BYTES = 10 * 1024 * 1024;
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

/** `availableActions` exactly as the contract's table defines them. */
export function computeActions(document: DocumentRecord): DocumentAction[] {
  if (document.status === 'FAILED') return ['retry', 'reject'];
  if (document.status !== 'NEEDS_REVIEW') return [];
  if (document.docType === 'unknown' || document.docType === null || document.docType === undefined) {
    return ['reject', 'reclassify'];
  }
  if (document.docType === 'invoice') {
    return document.extracted
      ? ['approve', 'approve_with_corrections', 'reject', 'reclassify']
      : ['approve_with_corrections', 'reject', 'reclassify'];
  }
  return ['approve', 'reject', 'reclassify'];
}

function summaryOf(data: Invoice | null | undefined): DocumentRecord['summary'] {
  if (!data) return null;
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

/** The request invoice as the GraphQL `Invoice` (defaults applied, absent optionals null). */
function toInvoice(input: NonNullable<ApproveRequest['data']>): Invoice {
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
      quantity: line.quantity ?? null,
      unitNetPrice: line.unitNetPrice ?? null,
      netValue: line.netValue,
      vatRate: line.vatRate,
    })),
    rateTotals: input.rateTotals.map((total) => ({ ...total })),
    totalNet: input.totalNet,
    totalVat: input.totalVat,
    totalGross: input.totalGross,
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
  private sessionUserId: string | null = null;
  private readonly listeners = new Set<(change: DocumentChange) => void>();
  private readonly pendingSteps = new Map<string, Step>();
  private readonly timers = new Map<string, ReturnType<typeof setTimeout>>();
  private nextStageRunId = 9000;

  constructor(options: MockDbOptions = {}) {
    this.options = {
      stepDelay: options.stepDelay ?? 1500,
      latency: options.latency ?? 0,
      persistSession: options.persistSession ?? false,
    };
    this.reset();
  }

  /** Back to the fixtures, signed out (or the persisted session), nothing pending. */
  reset(): void {
    for (const timer of this.timers.values()) clearTimeout(timer);
    this.timers.clear();
    this.pendingSteps.clear();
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

  login(email: string, password: string): User {
    const user = MOCK_USERS.find((candidate) => candidate.email === email.trim().toLowerCase());
    if (!user || password !== MOCK_PASSWORD) throw new MockApiError(401, 'invalid_credentials');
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
    const now = new Date();
    document.version += 1;
    document.updatedAt = iso(now);
    document.availableActions = computeActions(document);
    document.summary = summaryOf(document.final ?? document.extracted);
    this.emit({ kind: 'changed', before, after: document, at: document.updatedAt });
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
    const existing = this.documents.find(
      (document) => document.file.sha256 === file.sha256 && document.status !== 'REJECTED',
    );
    if (existing) throw new MockApiError(409, 'duplicate_document', undefined, { id: existing.id });

    const now = new Date();
    const id = crypto.randomUUID();
    const document: DocumentRecord = {
      id,
      version: 1,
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

  approve(user: User, id: string, request: ApproveRequest): ActionResult {
    const document = this.findVisible(user, id);
    this.checkVersion(document, request.version);
    if (document.status !== 'NEEDS_REVIEW') {
      throw new MockApiError(409, 'document_not_reviewable', { status: document.status });
    }
    if (document.docType === 'unknown' || !document.docType) {
      throw new MockApiError(409, 'document_type_required');
    }
    let final: Invoice;
    if (request.data === undefined) {
      if (!document.extracted) throw new MockApiError(422, 'document_data_required');
      final = structuredClone(document.extracted);
    } else {
      if (document.docType !== 'invoice') throw new MockApiError(422, 'document_data_not_supported');
      const errors = validateInvoiceInput(request.data);
      if (errors.length) throw new MockApiError(422, 'invalid_document_data', { errors });
      final = toInvoice(request.data);
    }
    this.update(document, (doc) => {
      doc.status = 'APPROVED';
      doc.final = final;
      doc.review = {
        decision: 'approved',
        reviewer: user,
        reviewedAt: iso(new Date()),
        rejectionReason: null,
        note: null,
        correctedFields: doc.extracted ? correctedFields(doc.extracted, final) : [],
      };
    });
    return this.result(document, null);
  }

  reject(user: User, id: string, request: RejectRequest): ActionResult {
    const document = this.findVisible(user, id);
    this.checkVersion(document, request.version);
    if (document.status !== 'NEEDS_REVIEW' && document.status !== 'FAILED') {
      throw new MockApiError(409, 'document_not_rejectable', { status: document.status });
    }
    const note = request.note?.replace(/\s+/g, ' ').trim() ?? '';
    if (request.reason === 'other' && !note) throw new MockApiError(422, 'note_required');
    this.update(document, (doc) => {
      doc.status = 'REJECTED';
      doc.failure = null;
      doc.review = {
        decision: 'rejected',
        reviewer: user,
        reviewedAt: iso(new Date()),
        rejectionReason: request.reason,
        note: note || null,
        correctedFields: [],
      };
    });
    return this.result(document, null);
  }

  retry(user: User, id: string, request: RetryRequest): ActionResult {
    const document = this.findVisible(user, id);
    this.checkVersion(document, request.version);
    if (document.status !== 'FAILED' || !document.failure) {
      throw new MockApiError(409, 'document_not_retryable', { status: document.status });
    }
    const stage = document.failure.stage;
    this.update(document, (doc) => {
      doc.status = INPUT_STATUS[stage];
      doc.failure = null;
    });
    this.schedule(document.id);
    return this.result(document, stage);
  }

  reclassify(user: User, id: string, request: ReclassifyRequest): ActionResult {
    const document = this.findVisible(user, id);
    this.checkVersion(document, request.version);
    if (document.status !== 'NEEDS_REVIEW') {
      throw new MockApiError(409, 'document_not_reclassifiable', { status: document.status });
    }
    this.update(document, (doc) => {
      doc.docType = request.docType;
      doc.department = DEPARTMENT_OF_TYPE[request.docType];
      doc.status = 'CLASSIFIED';
      doc.extracted = null;
      doc.final = null;
      doc.fieldStates = [];
      doc.findings = doc.findings.filter((finding) => finding.stage === 'text');
    });
    this.schedule(document.id);
    return this.result(document, 'extract');
  }

  // ---------------------------------------------------------- the pipeline

  /** The next simulated stage for a document still in processing, or null when it rests. */
  private nextStep(document: DocumentRecord): Step | null {
    const startedAt = new Date();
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

function reviewFinding(code: Finding['code'], stage: Stage, params: Record<string, string> = {}): Finding {
  return { code, kind: null, field: null, passed: false, params, stage };
}
