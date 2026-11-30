/* eslint-disable @typescript-eslint/no-confusing-void-expression -- QA tests index into known fixtures and use one-line callbacks */
// QA: useDocumentAction against the mock API: the version is always sent, a stale answer
// refetches and tells the user, other errors are left to the view, nothing is retried.
import { screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it, onTestFinished, vi, type Mock } from 'vitest';

import { changeLanguage } from '../lib/i18n';
import { ACCOUNTING_REVIEWER, ADMIN, renderWithProviders } from '../test/render';
import { mockDb, server } from '../test/server';
import { ApiError, isApiError } from './errors';
import { queryKeys } from './queryKeys';
import type { ActionResult } from './types';
import { isStaleDocumentError, useDocumentAction, type DocumentActionInput } from './useDocumentAction';

const NEEDS_REVIEW_INVOICE = '0b8c4aff-1755-571b-afbf-a413d22621a7'; // 06, version 5, accounting
const FAILED_EXTRACT = '7b929e10-06ee-5210-a735-6bea687998e3'; // 09, version 7, accounting

interface Probe {
  run: (input: DocumentActionInput) => void;
  onSuccess: Mock<(result: ActionResult, input: DocumentActionInput) => void>;
  onError: Mock<(error: unknown, input: DocumentActionInput) => void>;
}

function renderAction(user = ADMIN) {
  const probe: Probe = { run: () => undefined, onSuccess: vi.fn<(result: ActionResult, input: DocumentActionInput) => void>(), onError: vi.fn<(error: unknown, input: DocumentActionInput) => void>() };
  function Harness() {
    const mutation = useDocumentAction({ onSuccess: probe.onSuccess, onError: probe.onError });
    probe.run = (input) => {
      mutation.mutate(input);
    };
    return <p>{mutation.isPending ? 'pending' : mutation.isError ? 'failed' : mutation.isSuccess ? 'done' : 'idle'}</p>;
  }
  const rendered = renderWithProviders(<Harness />, { user });
  const invalidated: unknown[] = [];
  const spy = vi.spyOn(rendered.queryClient, 'invalidateQueries');
  const original = spy.getMockImplementation();
  spy.mockImplementation((filters, options) => {
    invalidated.push(filters?.queryKey);
    return original ? original(filters, options) : Promise.resolve();
  });
  return { ...rendered, probe, invalidated };
}

function recordBodies() {
  const bodies: { path: string; body: Record<string, unknown> }[] = [];
  server.events.on('request:start', ({ request }) => {
    const path = new URL(request.url).pathname;
    if (request.method === 'POST' && path.startsWith('/api/documents/')) {
      void request
        .clone()
        .json()
        .then((body: Record<string, unknown>) => bodies.push({ path, body }));
    }
  });
  onTestFinished(() => {
    server.events.removeAllListeners();
  });
  return bodies;
}

const run = (probe: Probe, input: DocumentActionInput) => {
  probe.run(input);
};

describe('useDocumentAction', () => {
  it('sends the version of every kind of action', async () => {
    const bodies = recordBodies();
    const { probe } = renderAction();

    run(probe, { action: 'approve', id: NEEDS_REVIEW_INVOICE, request: { version: 5 } });
    await waitFor(() => expect(probe.onSuccess).toHaveBeenCalledTimes(1));
    run(probe, { action: 'retry', id: FAILED_EXTRACT, request: { version: 7 } });
    await waitFor(() => expect(probe.onSuccess).toHaveBeenCalledTimes(2));
    mockDb.settle();
    const needsReview = mockDb.all().find((document) => document.status === 'NEEDS_REVIEW' && document.docType === 'invoice');
    if (!needsReview) throw new Error('no document to act on');
    const reclassifyVersion = needsReview.version;
    run(probe, { action: 'reclassify', id: needsReview.id, request: { version: reclassifyVersion, docType: 'customer_email' } });
    await waitFor(() => expect(probe.onSuccess).toHaveBeenCalledTimes(3));
    const rejectable = mockDb.all().find((document) => document.status === 'NEEDS_REVIEW' && document.id !== needsReview.id);
    if (!rejectable) throw new Error('no document to reject');
    const rejectVersion = rejectable.version;
    run(probe, { action: 'reject', id: rejectable.id, request: { version: rejectVersion, reason: 'illegible' } });
    await waitFor(() => expect(probe.onSuccess).toHaveBeenCalledTimes(4));

    expect(bodies.map((entry) => entry.path.split('/').at(-1))).toEqual(['approve', 'retry', 'reclassify', 'reject']);
    for (const { body } of bodies) expect(Number.isInteger(body.version)).toBe(true);
    expect(bodies.map((entry) => entry.body.version)).toEqual([5, 7, reclassifyVersion, rejectVersion]);
  });

  it('on success refetches the document, the lists and the errors view, then calls onSuccess with the result', async () => {
    const { probe, invalidated } = renderAction();
    run(probe, { action: 'approve', id: NEEDS_REVIEW_INVOICE, request: { version: 5 } });
    await waitFor(() => expect(probe.onSuccess).toHaveBeenCalled());

    const [result, input] = probe.onSuccess.mock.calls[0] as [ActionResult, DocumentActionInput];
    expect(result).toMatchObject({ id: NEEDS_REVIEW_INVOICE, status: 'APPROVED', version: 6 });
    expect(input.action).toBe('approve');
    expect(invalidated).toEqual(
      expect.arrayContaining([queryKeys.documents.detail(NEEDS_REVIEW_INVOICE), queryKeys.documents.lists, queryKeys.failed.all]),
    );
    expect(screen.queryByText('Dokument zmienił się w międzyczasie')).not.toBeInTheDocument();
  });

  it('a stale version refetches and shows a translated warning, then still calls onError', async () => {
    const { probe, invalidated } = renderAction();
    run(probe, { action: 'approve', id: NEEDS_REVIEW_INVOICE, request: { version: 4 } });

    expect(await screen.findByText('Dokument zmienił się w międzyczasie')).toBeInTheDocument();
    expect(screen.getByText(/Widok pokazuje już aktualną wersję/)).toBeInTheDocument();
    expect(invalidated).toEqual(
      expect.arrayContaining([queryKeys.documents.detail(NEEDS_REVIEW_INVOICE), queryKeys.documents.lists, queryKeys.failed.all]),
    );
    expect(probe.onSuccess).not.toHaveBeenCalled();
    const error = probe.onError.mock.calls[0]?.[0];
    expect(isApiError(error, 'document_version_conflict')).toBe(true);
    expect(mockDb.find(NEEDS_REVIEW_INVOICE)?.status).toBe('NEEDS_REVIEW');
  });

  it('the warning follows the language', async () => {
    await changeLanguage('en');
    const { probe } = renderAction();
    run(probe, { action: 'approve', id: NEEDS_REVIEW_INVOICE, request: { version: 1 } });

    expect(await screen.findByText('The document changed in the meantime')).toBeInTheDocument();
  });

  it.each([
    ['retry', 'document_not_retryable'],
    ['approve', 'document_not_reviewable'],
    ['reclassify', 'document_not_reclassifiable'],
    ['reject', 'document_not_rejectable'],
  ] as const)('%s on a document whose status no longer allows it (%s) is handled like a conflict', async (action, code) => {
    mockDb.signInAs(ADMIN);
    // An approved document allows none of the four; a version that matches shows it is the status that refuses.
    const approved = mockDb.all().find((document) => document.status === 'APPROVED');
    if (!approved) throw new Error('fixture missing');
    const input: DocumentActionInput =
      action === 'reclassify'
        ? { action, id: approved.id, request: { version: approved.version, docType: 'invoice' } }
        : action === 'reject'
          ? { action, id: approved.id, request: { version: approved.version, reason: 'illegible' } }
          : { action, id: approved.id, request: { version: approved.version } };
    const { probe, invalidated } = renderAction();
    run(probe, input);

    expect(await screen.findByText('Dokument zmienił się w międzyczasie')).toBeInTheDocument();
    expect(isApiError(probe.onError.mock.calls[0]?.[0], code)).toBe(true);
    expect(invalidated).toContainEqual(queryKeys.documents.detail(approved.id));
  });

  it('other errors are left to the view: no toast, no refetch', async () => {
    const { probe, invalidated } = renderAction();
    run(probe, { action: 'reject', id: FAILED_EXTRACT, request: { version: 7, reason: 'other', note: '  ' } });

    await waitFor(() => expect(probe.onError).toHaveBeenCalled());
    expect(isApiError(probe.onError.mock.calls[0]?.[0], 'note_required')).toBe(true);
    expect(screen.queryByText('Dokument zmienił się w międzyczasie')).not.toBeInTheDocument();
    expect(invalidated).toEqual([]);
  });

  it('a document outside the reviewer scope is document_not_found, not a conflict', async () => {
    const { probe } = renderAction(ACCOUNTING_REVIEWER);
    run(probe, { action: 'retry', id: '30e469a0-20ac-5406-acc9-4c693b3e490b', request: { version: 6 } });

    await waitFor(() => expect(probe.onError).toHaveBeenCalled());
    expect(isApiError(probe.onError.mock.calls[0]?.[0], 'document_not_found')).toBe(true);
    expect(screen.queryByText('Dokument zmienił się w międzyczasie')).not.toBeInTheDocument();
  });

  it('never repeats an action: a 500 reaches the server once', async () => {
    let calls = 0;
    server.use(
      http.post('*/api/documents/:id/approve', () => {
        calls += 1;
        return HttpResponse.json({ code: 'internal_error' }, { status: 500 });
      }),
    );
    const { probe } = renderAction();
    run(probe, { action: 'approve', id: NEEDS_REVIEW_INVOICE, request: { version: 5 } });

    await waitFor(() => expect(probe.onError).toHaveBeenCalled());
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(calls).toBe(1);
  });

  it('isStaleDocumentError knows exactly the six stale codes', () => {
    for (const code of ['document_version_conflict', 'document_not_reviewable', 'document_not_rejectable', 'document_not_retryable', 'document_not_stuck', 'document_not_reclassifiable'] as const) {
      expect(isStaleDocumentError(new ApiError({ status: 409, code }))).toBe(true);
    }
    for (const code of ['document_type_required', 'note_required', 'invalid_document_data', 'document_not_found', 'network_error'] as const) {
      expect(isStaleDocumentError(new ApiError({ status: 409, code }))).toBe(false);
    }
    expect(isStaleDocumentError(new Error('document_version_conflict'))).toBe(false);
    expect(isStaleDocumentError(null)).toBe(false);
  });
});
