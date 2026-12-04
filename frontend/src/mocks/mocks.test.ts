// The mock API behaves as the contract says: scope, lists, actions with versions, the
// simulated pipeline after upload/retry/reclassify, and the WebSocket events.
import { describe, expect, it } from 'vitest';

import {
  approveDocument,
  fetchDocumentText,
  reclassifyDocument,
  rejectDocument,
  retryDocument,
  uploadDocument,
  validateDocumentData,
} from '../api/documents';
import { apiFetch } from '../api/http';
import { login } from '../api/auth';
import { ApiError } from '../api/errors';
import { gqlRequest } from '../api/graphql';
import type { DocumentEvent, InvoiceInput } from '../api/types';
import { mockDb } from '../test/server';
import { FIXTURE_NEEDS_REVIEW, FIXTURE_TOTAL } from '../test/fixtureCounts';
import { computeActions, correctedFields, sellerNameKey, SUPPLIER_CODES, type DocumentChange } from './db';
import { ACCOUNTING_REVIEWER, ADMIN } from './fixtures';
import * as disabled from './start.disabled';
import { parse } from 'graphql';
import type { TypedDocumentNode } from '@graphql-typed-document-node/core';
import approveWithCorrections from '@contract/fixtures/rest/approve-with-corrections.request.json';
import validateRequest from '@contract/fixtures/rest/validate.request.json';
import validateResponse from '@contract/fixtures/rest/validate.response.json';
import { validateInvoice } from './rules';

const INVOICE_NEEDS_REVIEW = '0b8c4aff-1755-571b-afbf-a413d22621a7'; // 06, v5, accounting
const FAILED_EXTRACT = '7b929e10-06ee-5210-a735-6bea687998e3'; // 09, v7, accounting
const FAILED_CLASSIFY = '30e469a0-20ac-5406-acc9-4c693b3e490b'; // 08, v6, no department
/** The moment the fixtures show (events/hello.json). */
const FIXTURE_NOW = new Date('2026-11-23T11:00:00.000Z');

function byStatus(status: string) {
  const document = mockDb.all().find((candidate) => candidate.status === status);
  if (!document) throw new Error(`no fixture in ${status}`);
  return document;
}

function query<T>(source: string): TypedDocumentNode<T, Record<string, unknown>> {
  return parse(source);
}

interface ListResult {
  documents: {
    totalCount: number;
    nodes: { id: string; status: string; file: { filename: string } }[];
    pageInfo: { hasNextPage: boolean; endCursor: string | null };
    statusCounts: { status: string; count: number }[];
  };
}

const LIST = query<ListResult>(`
  query List($filter: DocumentFilter, $page: PageInput, $order: DocumentOrder) {
    documents(filter: $filter, page: $page, order: $order) {
      totalCount
      nodes { id status file { filename } }
      pageInfo { hasNextPage endCursor }
      statusCounts { status count }
    }
  }`);

const DETAIL = query<{ document: { id: string; version: number; status: string; stageRuns: { errorMessage: string | null }[] } | null }>(
  'query One($id: ID!) { document(id: $id) { id version status stageRuns { errorMessage } } }',
);

async function failure(promise: Promise<unknown>): Promise<ApiError> {
  try {
    await promise;
  } catch (error) {
    if (error instanceof ApiError) return error;
    throw error;
  }
  throw new Error('expected a failure');
}

/** Fixture 14: an unknown document waiting for a person to pick its type. */
function unknownNeedingReview() {
  const document = mockDb.all().find((candidate) => candidate.status === 'NEEDS_REVIEW' && candidate.docType === 'unknown');
  if (!document) throw new Error('fixture 14 is missing');
  return document;
}

describe('lists', () => {
  it('admins see every fixture, newest first, with counts per status', async () => {
    mockDb.signInAs(ADMIN);
    const { documents } = await gqlRequest(LIST, {});

    expect(documents.totalCount).toBe(FIXTURE_TOTAL);
    expect(documents.statusCounts.find((entry) => entry.status === 'NEEDS_REVIEW')?.count).toBe(FIXTURE_NEEDS_REVIEW);
    expect(documents.nodes[0]?.file.filename).toBe('zapytanie-o-termin-kursu.eml');
  });

  it('a reviewer sees their department and their own department-less uploads only', async () => {
    mockDb.signInAs(ACCOUNTING_REVIEWER);
    const { documents } = await gqlRequest(LIST, { page: { first: 100 } });

    expect(documents.totalCount).toBe(10);
    expect(documents.nodes.map((node) => node.id)).not.toContain(FAILED_CLASSIFY);
    expect((await gqlRequest(DETAIL, { id: FAILED_CLASSIFY })).document).toBeNull();
  });

  it('hides technical stage messages from reviewers', async () => {
    mockDb.signInAs(ADMIN);
    const admin = await gqlRequest(DETAIL, { id: FAILED_EXTRACT });
    mockDb.signInAs(ACCOUNTING_REVIEWER);
    const reviewer = await gqlRequest(DETAIL, { id: FAILED_EXTRACT });

    expect(admin.document?.stageRuns.some((run) => run.errorMessage)).toBe(true);
    expect(reviewer.document?.stageRuns.every((run) => run.errorMessage === null)).toBe(true);
  });

  it('filters, and status counts ignore the status part of the filter', async () => {
    mockDb.signInAs(ADMIN);
    const { documents } = await gqlRequest(LIST, { filter: { status: ['FAILED'], department: ['accounting'] } });

    expect(documents.nodes.map((node) => node.id)).toEqual([FAILED_EXTRACT]);
    const counts = Object.fromEntries(documents.statusCounts.map((entry) => [entry.status, entry.count]));
    expect(counts.NEEDS_REVIEW).toBe(3);
  });

  it('searches file names, invoice numbers and NIPs', async () => {
    mockDb.signInAs(ADMIN);
    const byNumber = await gqlRequest(LIST, { filter: { search: '150/09' } });
    const byNip = await gqlRequest(LIST, { filter: { search: 'PL 159-697-04-73' } });

    expect(byNumber.documents.nodes.map((node) => node.id)).toContain(INVOICE_NEEDS_REVIEW);
    expect(byNip.documents.nodes.map((node) => node.id)).toContain(INVOICE_NEEDS_REVIEW);
  });

  it('pages forward with cursors and refuses a cursor of another query', async () => {
    mockDb.signInAs(ADMIN);
    const first = await gqlRequest(LIST, { page: { first: 5 } });
    const second = await gqlRequest(LIST, { page: { first: 5, after: first.documents.pageInfo.endCursor } });
    const ids = [...first.documents.nodes, ...second.documents.nodes].map((node) => node.id);

    expect(new Set(ids).size).toBe(10);
    expect(second.documents.pageInfo.hasNextPage).toBe(true);
    const error = await failure(
      gqlRequest(LIST, { order: 'received_at_asc', page: { after: first.documents.pageInfo.endCursor } }),
    );
    expect(error.code).toBe('invalid_cursor');
    expect((await failure(gqlRequest(LIST, { page: { first: 101 } }))).code).toBe('invalid_request');
  });

  it('answers stats for the fixture range and refuses a reversed range', async () => {
    mockDb.signInAs(ADMIN);
    const STATS = query<{ stats: { received: number; throughput: unknown[] } }>(
      'query S($r: DateRange!) { stats(range: $r) { received throughput { date } } }',
    );
    const stats = await gqlRequest(STATS, { r: { from: '2026-10-25', to: '2026-11-23' } });
    expect(stats.stats.received).toBe(348);
    expect((await gqlRequest(STATS, { r: { from: '2026-11-20', to: '2026-11-23' } })).stats.throughput).toHaveLength(4);
    expect((await failure(gqlRequest(STATS, { r: { from: '2026-11-23', to: '2026-11-01' } }))).code).toBe('invalid_date_range');
  });
});

describe('actions', () => {
  it('approve: bumps the version, keeps the extracted data as final, records the review', async () => {
    mockDb.signInAs(ACCOUNTING_REVIEWER);
    const result = await approveDocument(INVOICE_NEEDS_REVIEW, { version: 5 });

    expect(result).toEqual({ id: INVOICE_NEEDS_REVIEW, status: 'APPROVED', version: 6, assignmentVersion: 1, department: 'accounting', resumedStage: null });
    const document = mockDb.find(INVOICE_NEEDS_REVIEW);
    expect(document?.final).toEqual(document?.extracted);
    expect(document?.review).toMatchObject({ decision: 'approved', reviewer: ACCOUNTING_REVIEWER, correctedFields: [] });
    expect(document?.availableActions).toEqual([]);
  });

  it('approve with corrections: the whole invoice, correctedFields computed', async () => {
    mockDb.signInAs(ADMIN);
    await approveDocument(INVOICE_NEEDS_REVIEW, approveWithCorrections as { version: number; data: InvoiceInput });

    const document = mockDb.find(INVOICE_NEEDS_REVIEW);
    expect(document?.review?.correctedFields).toEqual(['totalGross']);
    expect(document?.summary?.totalGross).toBe('3221.25');
  });

  it('approve with invalid data: invalid_document_data with paths relative to data', async () => {
    mockDb.signInAs(ADMIN);
    const data = structuredClone(approveWithCorrections.data) as InvoiceInput;
    data.payment.bankAccount = 'PL12';
    const error = await failure(approveDocument(INVOICE_NEEDS_REVIEW, { version: 5, data }));

    expect(error.code).toBe('invalid_document_data');
    expect(error.details.errors).toContainEqual({ path: 'payment.bankAccount', type: 'string_pattern_mismatch' });
  });

  it('refuses a stale version with the current status and version', async () => {
    mockDb.signInAs(ADMIN);
    await rejectDocument(INVOICE_NEEDS_REVIEW, { version: 5, reason: 'illegible' });
    const error = await failure(approveDocument(INVOICE_NEEDS_REVIEW, { version: 5 }));

    expect(error).toMatchObject({ status: 409, code: 'document_version_conflict', details: { status: 'REJECTED', version: 6 } });
  });

  it('refuses actions the status does not allow', async () => {
    mockDb.signInAs(ADMIN);
    expect((await failure(retryDocument(INVOICE_NEEDS_REVIEW, { version: 5 }))).code).toBe('document_not_retryable');
    expect((await failure(approveDocument(FAILED_EXTRACT, { version: 7 }))).code).toBe('document_not_reviewable');
    const unknown = unknownNeedingReview();
    expect((await failure(approveDocument(unknown.id, { version: unknown.version }))).code).toBe('document_type_required');
  });

  it('reject: "other" needs a note', async () => {
    mockDb.signInAs(ADMIN);
    expect((await failure(rejectDocument(FAILED_EXTRACT, { version: 7, reason: 'other', note: '   ' }))).code).toBe('note_required');
    const result = await rejectDocument(FAILED_EXTRACT, { version: 7, reason: 'other', note: ' Skan  z innej firmy ' });

    expect(result.status).toBe('REJECTED');
    expect(mockDb.find(FAILED_EXTRACT)?.review).toMatchObject({ rejectionReason: 'other', note: 'Skan z innej firmy' });
    expect(mockDb.find(FAILED_EXTRACT)?.failure).toBeNull();
  });

  it('retry resumes at the failed stage and the pipeline moves on', async () => {
    mockDb.signInAs(ADMIN);
    const result = await retryDocument(FAILED_EXTRACT, { version: 7 });

    expect(result).toMatchObject({ status: 'CLASSIFIED', version: 8, resumedStage: 'extract' });
    mockDb.settle();
    const document = mockDb.find(FAILED_EXTRACT);
    expect(document?.status).toBe('NEEDS_REVIEW');
    expect(document?.availableActions).toEqual(['approve_with_corrections', 'reject', 'reclassify']);
  });

  it('reclassify routes to the new department; a reviewer then loses the document', async () => {
    mockDb.signInAs(ACCOUNTING_REVIEWER);
    const changes: DocumentChange[] = [];
    mockDb.subscribe((change) => changes.push(change));
    const result = await reclassifyDocument(INVOICE_NEEDS_REVIEW, { version: 5, docType: 'customer_email' });

    expect(result).toMatchObject({ status: 'CLASSIFIED', department: 'customer_service', resumedStage: 'extract' });
    expect(changes[0]?.before?.department).toBe('accounting');
    expect((await failure(approveDocument(INVOICE_NEEDS_REVIEW, { version: 6 }))).code).toBe('document_not_found');
    mockDb.settle();
    expect(mockDb.find(INVOICE_NEEDS_REVIEW)?.findings.at(-1)).toMatchObject({ code: 'no_extractor_for_type', params: { doc_type: 'customer_email' } });
  });
});

describe('upload', () => {
  it('accepts a file as RECEIVED and simulates its way to NEEDS_REVIEW', async () => {
    mockDb.signInAs(ACCOUNTING_REVIEWER);
    const accepted = await uploadDocument(new File(['%PDF-1.7 test'], 'skan.pdf', { type: 'application/pdf' }));

    expect(accepted.status).toBe('RECEIVED');
    mockDb.runPendingSteps();
    expect(mockDb.find(accepted.id)?.status).toBe('TEXT_READY');
    mockDb.runPendingSteps();
    const document = mockDb.find(accepted.id);
    expect(document).toMatchObject({ status: 'NEEDS_REVIEW', docType: 'unknown', version: 3, uploadedBy: ACCOUNTING_REVIEWER });
    expect(document?.availableActions).toEqual(['reject', 'reclassify']);
    // Their own department-less upload stays visible to the reviewer.
    expect((await gqlRequest(DETAIL, { id: accepted.id })).document?.status).toBe('NEEDS_REVIEW');
  });

  it('refuses empty, unsupported and duplicate files with the contract codes', async () => {
    mockDb.signInAs(ADMIN);
    expect((await failure(uploadDocument(new File([], 'a.pdf')))).code).toBe('empty_file');
    expect((await failure(uploadDocument(new File(['x'], 'a.docx')))).code).toBe('unsupported_file_type');
    await uploadDocument(new File(['same'], 'a.png'));
    expect((await failure(uploadDocument(new File(['same'], 'b.png')))).status).toBe(409);
  });
});

describe('WebSocket', () => {
  function connect(): Promise<{ messages: unknown[]; socket: WebSocket; closed: Promise<CloseEvent> }> {
    return new Promise((resolve) => {
      const socket = new WebSocket(`ws://${window.location.host}/ws`);
      const messages: unknown[] = [];
      const closed = new Promise<CloseEvent>((done) => {
        socket.addEventListener('close', done);
      });
      socket.addEventListener('message', (event: MessageEvent<string>) => {
        messages.push(JSON.parse(event.data));
        if (messages.length === 1) resolve({ messages, socket, closed });
      });
      socket.addEventListener('close', () => {
        resolve({ messages, socket, closed });
      });
    });
  }

  it('closes with 4401 without a session', async () => {
    const { closed } = await connect();
    expect((await closed).code).toBe(4401);
  });

  it('says hello, then sends the events the user may see', async () => {
    mockDb.signInAs(ACCOUNTING_REVIEWER);
    const { messages, socket } = await connect();
    expect(messages[0]).toMatchObject({ type: 'hello', protocol: 1, heartbeatSeconds: 25 });

    await approveDocument(INVOICE_NEEDS_REVIEW, { version: 5 });
    mockDb.signInAs(ADMIN);
    await retryDocument(FAILED_CLASSIFY, { version: 6 }); // the admin's department-less document
    mockDb.signInAs(ACCOUNTING_REVIEWER);
    await new Promise((resolve) => setTimeout(resolve, 20));

    const events = messages.slice(1) as DocumentEvent[];
    expect(events).toEqual([
      expect.objectContaining({ type: 'document.status_changed', id: INVOICE_NEEDS_REVIEW, status: 'APPROVED', version: 6 }),
    ]);
    socket.close();
  });

  it('closes with 4400 on anything but pong', async () => {
    mockDb.signInAs(ADMIN);
    const { socket, closed } = await connect();
    socket.send('{"type":"subscribe"}');
    expect((await closed).code).toBe(4400);
  });
});

describe('contract 1.1: validate, final findings, stuck retry, duplicates, files, sign-in limit', () => {
  const ACTIONS = query<{ document: { availableActions: string[] } | null }>(
    'query A($id: ID!) { document(id: $id) { availableActions } }',
  );

  it('POST /validate answers what the backend answers for the fixture request, and changes nothing', async () => {
    mockDb.signInAs(ACCOUNTING_REVIEWER);
    const result = await validateDocumentData(INVOICE_NEEDS_REVIEW, validateRequest as { data: InvoiceInput });

    expect(result).toEqual(validateResponse);
    expect(mockDb.find(INVOICE_NEEDS_REVIEW)?.version).toBe(5);
  });

  it('the mock rules give the backend findings of every fixture', () => {
    for (const document of mockDb.all()) {
      // The rules alone: the supplier-account finding comes from the account history, not the invoice.
      const rules = document.findings.filter(
        (finding) => finding.stage === 'validate' && !SUPPLIER_CODES.has(finding.code),
      );
      if (document.extracted && 'number' in document.extracted && rules.length) {
        const { findings } = validateInvoice(document.extracted, { referenceDate: document.referenceDate });
        expect(findings, document.file.filename).toEqual(rules.map((finding) => Object.fromEntries(Object.entries(finding).filter(([key]) => key !== '__typename'))));
      }
      if (document.finalFindings.length && document.final && 'number' in document.final) {
        expect(validateInvoice(document.final, { referenceDate: document.referenceDate }), document.file.filename).toEqual({
          findings: document.finalFindings,
          fieldStates: document.finalFieldStates,
        });
      }
    }
  });

  it('validate refuses what approve refuses', async () => {
    mockDb.signInAs(ADMIN);
    const data = structuredClone(validateRequest.data) as InvoiceInput;
    data.payment.bankAccount = 'PL12';
    expect((await failure(validateDocumentData(INVOICE_NEEDS_REVIEW, { data }))).code).toBe('invalid_document_data');
    expect((await failure(validateDocumentData(FAILED_EXTRACT, { data }))).code).toBe('document_not_reviewable');
    expect((await failure(validateDocumentData(unknownNeedingReview().id, { data }))).code).toBe('document_type_required');
    const missing = await failure(apiFetch(`/api/documents/${INVOICE_NEEDS_REVIEW}/validate`, { method: 'POST', body: '{}', headers: { 'Content-Type': 'application/json' } }));
    expect(missing).toMatchObject({ code: 'invalid_request', details: { errors: [{ path: 'data', type: 'missing' }] } });
  });

  it('approve with data stores the rule results of final, also when rules still fail', async () => {
    mockDb.signInAs(ADMIN);
    await approveDocument(INVOICE_NEEDS_REVIEW, { version: 5, data: validateRequest.data as InvoiceInput });

    const document = mockDb.find(INVOICE_NEEDS_REVIEW);
    expect(document?.status).toBe('APPROVED');
    // The same result as `POST /validate` (the supplier's first account included: passed, informational).
    expect(document?.finalFindings).toEqual(validateResponse.findings);
    expect(document?.finalFieldStates).toEqual(validateResponse.fieldStates);
    expect(document?.finalFieldStates.find((entry) => entry.path === 'payment.bankAccount'))
      .toMatchObject({ state: 'confirmed', rule: null, findings: [] });
    // The pipeline's findings about `extracted` stay as they were.
    expect(document?.findings.some((finding) => finding.code === 'totals' && !finding.passed)).toBe(true);
  });

  it('approve without data keeps the final findings empty', async () => {
    mockDb.signInAs(ADMIN);
    await approveDocument(INVOICE_NEEDS_REVIEW, { version: 5 });
    expect(mockDb.find(INVOICE_NEEDS_REVIEW)?.finalFindings).toEqual([]);
  });

  it('a known type without a data schema is approved without data, final stays null', async () => {
    mockDb.signInAs(ADMIN);
    const unknown = unknownNeedingReview();
    await reclassifyDocument(unknown.id, { version: unknown.version, docType: 'trainee_request' });
    mockDb.settle();
    const document = mockDb.find(unknown.id);
    expect(document?.availableActions).toEqual(['approve', 'reject', 'reclassify']);
    const result = await approveDocument(unknown.id, { version: document?.version ?? 0 });

    expect(result.status).toBe('APPROVED');
    expect(mockDb.find(unknown.id)).toMatchObject({ final: null, summary: null, finalFindings: [], review: { correctedFields: [] } });
  });

  it('stuck documents: retry for admins only, the status kept, the stage queued again', async () => {
    const stuck = byStatus('CLASSIFIED'); // 07, unchanged since 23 Nov
    const version = stuck.version;
    mockDb.signInAs(ACCOUNTING_REVIEWER);
    expect((await gqlRequest(ACTIONS, { id: stuck.id })).document?.availableActions).toEqual([]);
    expect(await failure(retryDocument(stuck.id, { version }))).toMatchObject({
      status: 409,
      code: 'document_not_stuck',
      details: { status: 'CLASSIFIED' },
    });

    mockDb.signInAs(ADMIN);
    expect((await gqlRequest(ACTIONS, { id: stuck.id })).document?.availableActions).toEqual(['retry']);
    const result = await retryDocument(stuck.id, { version });
    expect(result).toMatchObject({ status: 'CLASSIFIED', version: version + 1, resumedStage: 'extract' });
    // Just touched: not stuck any more.
    expect((await gqlRequest(ACTIONS, { id: stuck.id })).document?.availableActions).toEqual([]);
    expect((await failure(retryDocument(stuck.id, { version: version + 1 }))).code).toBe('document_not_stuck');
    mockDb.settle();
    expect(mockDb.find(stuck.id)?.status).toBe('NEEDS_REVIEW');
  });

  it('a fresh upload is not stuck, and approved documents are not retryable', async () => {
    mockDb.signInAs(ADMIN);
    const accepted = await uploadDocument(new File(['fresh'], 'fresh.pdf'));
    expect((await failure(retryDocument(accepted.id, { version: 1 }))).code).toBe('document_not_stuck');
    const approved = byStatus('APPROVED');
    expect((await failure(retryDocument(approved.id, { version: approved.version }))).code).toBe('document_not_retryable');
  });

  it('the same bytes stay a duplicate after the first upload was rejected', async () => {
    mockDb.signInAs(ADMIN);
    const first = await uploadDocument(new File(['twice'], 'a.pdf'));
    mockDb.settle();
    await rejectDocument(first.id, { version: mockDb.find(first.id)?.version ?? 0, reason: 'illegible' });
    const error = await failure(uploadDocument(new File(['twice'], 'b.pdf')));

    expect(error).toMatchObject({ status: 409, code: 'duplicate_document', documentId: first.id });
  });

  it('files: XML is an attachment fetched as text; files and pages revalidate their cache', async () => {
    mockDb.signInAs(ADMIN);
    const xml = mockDb.all().find((document) => document.file.contentType === 'application/xml');
    const pdf = mockDb.all().find((document) => document.file.contentType === 'application/pdf' && document.pages.length);
    if (!xml || !pdf) throw new Error('fixtures missing');

    const xmlResponse = await apiFetch(xml.file.url);
    expect(xmlResponse.headers.get('Content-Disposition')).toMatch(/^attachment;/);
    expect(xmlResponse.headers.get('X-Content-Type-Options')).toBe('nosniff');
    expect(xmlResponse.headers.get('Cache-Control')).toBe('private, no-cache');
    expect(xmlResponse.headers.get('ETag')).toBe(`"${xml.file.sha256}"`);
    expect(await fetchDocumentText(xml.file.url)).toContain('<Faktura');

    const page = await apiFetch(pdf.pages[0]?.url ?? '');
    expect(page.headers.get('Content-Disposition')).toBe('inline');
    expect(page.headers.get('Cache-Control')).toBe('private, no-cache');
    expect((await apiFetch(pdf.file.url)).headers.get('Content-Disposition')).toMatch(/^inline;/);
  });

  it('sign-in: after 5 failures for one e-mail, 429 with retryAfter until the window passes', async () => {
    for (let attempt = 0; attempt < 5; attempt++) {
      expect((await failure(login({ email: ADMIN.email, password: 'wrong' }))).code).toBe('invalid_credentials');
    }
    const limited = await failure(login({ email: ADMIN.email, password: 'demo' }));
    expect(limited).toMatchObject({ status: 429, code: 'too_many_requests' });
    expect(limited.details.retryAfter).toBeGreaterThan(0);
    expect(limited.details.retryAfter).toBeLessThanOrEqual(15 * 60);
    // Another e-mail is not affected.
    expect((await login({ email: ACCOUNTING_REVIEWER.email, password: 'demo' })).id).toBe(ACCOUNTING_REVIEWER.id);
  });
});

describe('helpers', () => {
  it('computes availableActions by the contract table', () => {
    const fixtures = mockDb.all();
    for (const document of fixtures) {
      expect(computeActions(document, 'admin', FIXTURE_NOW), document.file.filename).toEqual(document.availableActions);
    }
  });

  it('lists corrected leaf paths', () => {
    expect(correctedFields({ a: { b: 1 }, lines: [{ x: 1 }, { x: 2 }] }, { a: { b: 1 }, lines: [{ x: 1 }, { x: 3 }] })).toEqual(['lines[1].x']);
  });

  it('the disabled bootstrap exports what start.ts exports', async () => {
    const enabled = await import('./start');
    expect(Object.keys(disabled).sort()).toEqual(Object.keys(enabled).sort());
    expect(disabled.mocksActive).toBe(false);
    expect(disabled.mockAccountHint).toBeNull();
  });
});

describe('supplier history (trust on first use, review/bank_history.py)', () => {
  const KOSIEC = INVOICE_NEEDS_REVIEW; // fixture 06: the seller has no approved invoice yet
  const BUDZYN_ACCOUNT = '65098128657135216173113632'; // on fixture 01, approved automatically
  const BUDZYN_NIP = '3779358054';

  function corrected(change: (data: InvoiceInput) => void): InvoiceInput {
    const data = structuredClone(validateRequest.data) as InvoiceInput;
    change(data);
    return data;
  }
  const supplier = (findings: readonly { code: string }[]) => findings.filter((finding) => SUPPLIER_CODES.has(finding.code));

  it('a seller without approved invoices gets the passed note only', async () => {
    mockDb.signInAs(ADMIN);
    const result = await validateDocumentData(KOSIEC, { data: corrected(() => undefined) });
    expect(supplier(result.findings)).toEqual([expect.objectContaining({ code: 'new_supplier_account', passed: true })]);
  });

  it("another seller's account fails at the account, next to the passed note", async () => {
    mockDb.signInAs(ADMIN);
    const result = await validateDocumentData(KOSIEC, { data: corrected((data) => { data.payment.bankAccount = BUDZYN_ACCOUNT; }) });
    expect(supplier(result.findings)).toEqual([
      expect.objectContaining({ code: 'new_supplier_account', passed: true }),
      expect.objectContaining({ code: 'bank_account_other_seller', passed: false, field: 'payment.bankAccount', params: { account: BUDZYN_ACCOUNT, known_nips: BUDZYN_NIP } }),
    ]);
    expect(result.fieldStates.find((entry) => entry.path === 'payment.bankAccount')).toMatchObject({ state: 'rule_failed', rule: 'bank_account_other_seller' });
  });

  it("a known supplier's name under another NIP fails at the seller's NIP", async () => {
    mockDb.signInAs(ADMIN);
    const result = await validateDocumentData(KOSIEC, { data: corrected((data) => { data.seller.name = 'UBEZPIECZENIA BUDZYN spółka akcyjna'; }) });
    expect(supplier(result.findings)).toContainEqual(
      expect.objectContaining({ code: 'seller_name_other_nip', field: 'seller.nip', params: { name: 'UBEZPIECZENIA BUDZYN spółka akcyjna', known_nips: BUDZYN_NIP } }),
    );
  });

  it("the seller's own account approved earlier (even automatically) gives no finding; another one is a change", async () => {
    mockDb.signInAs(ADMIN);
    const budzyn = '90f3bbaf-7dc6-5bd7-a45e-56d29ef32cb7'; // fixture 04, same seller as 01
    const own = mockDb.find(budzyn)?.extracted;
    if (!own || !('number' in own)) throw new Error('no invoice');
    // The approve-with-corrections body of the same data: the request shape, no typename.
    const data = Object.fromEntries(Object.entries(structuredClone(own)).filter(([key]) => key !== '__typename')) as unknown as InvoiceInput;
    expect(supplier((await validateDocumentData(budzyn, { data })).findings)).toEqual([]);
    data.payment.bankAccount = '61109010140000071219812874';
    expect(supplier((await validateDocumentData(budzyn, { data })).findings)).toEqual([
      expect.objectContaining({ code: 'bank_account_changed', params: { account: '61109010140000071219812874', known_accounts: BUDZYN_ACCOUNT } }),
    ]);
  });

  it('compares names without case, diacritics, punctuation or the spelling of the legal form', () => {
    expect(sellerNameKey('Biuro Kosiec Sp. z o.o.')).toBe(sellerNameKey('BIURO KOSIEC spółka z ograniczoną odpowiedzialnością'));
    expect(sellerNameKey('Łódzka  Hurtownia, S.A.')).toBe(sellerNameKey('lodzka hurtownia spolka akcyjna'));
    expect(sellerNameKey('Biuro Kosiec')).not.toBe(sellerNameKey('Biuro Kosiec Sp. z o.o.'));
  });
});
