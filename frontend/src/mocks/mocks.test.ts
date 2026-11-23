// The mock API behaves as the contract says: scope, lists, actions with versions, the
// simulated pipeline after upload/retry/reclassify, and the WebSocket events.
import { describe, expect, it } from 'vitest';

import { approveDocument, reclassifyDocument, rejectDocument, retryDocument, uploadDocument } from '../api/documents';
import { ApiError } from '../api/errors';
import { gqlRequest } from '../api/graphql';
import type { DocumentEvent, InvoiceInput } from '../api/types';
import { mockDb } from '../test/server';
import { computeActions, correctedFields, type DocumentChange } from './db';
import { ACCOUNTING_REVIEWER, ADMIN } from './fixtures';
import * as disabled from './start.disabled';
import { parse } from 'graphql';
import type { TypedDocumentNode } from '@graphql-typed-document-node/core';
import approveWithCorrections from '@contract/fixtures/rest/approve-with-corrections.request.json';

const INVOICE_NEEDS_REVIEW = '0b8c4aff-1755-571b-afbf-a413d22621a7'; // 06, v5, accounting
const FAILED_EXTRACT = '7b929e10-06ee-5210-a735-6bea687998e3'; // 09, v7, accounting
const FAILED_CLASSIFY = '30e469a0-20ac-5406-acc9-4c693b3e490b'; // 08, v6, no department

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
  it('admins see all 14 fixtures, newest first, with counts per status', async () => {
    mockDb.signInAs(ADMIN);
    const { documents } = await gqlRequest(LIST, {});

    expect(documents.totalCount).toBe(14);
    expect(documents.statusCounts.find((entry) => entry.status === 'NEEDS_REVIEW')?.count).toBe(4);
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

    expect(result).toEqual({ id: INVOICE_NEEDS_REVIEW, status: 'APPROVED', version: 6, department: 'accounting', resumedStage: null });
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

describe('helpers', () => {
  it('computes availableActions by the contract table', () => {
    const fixtures = mockDb.all();
    for (const document of fixtures) {
      expect(computeActions(document), document.file.filename).toEqual(document.availableActions);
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
