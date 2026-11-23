// The API layer against the mock server: REST calls, error shapes, the session signal,
// GraphQL with typed documents and contract error codes.
import { parse } from 'graphql';
import { http, HttpResponse } from 'msw';
import { describe, expect, it, onTestFinished, vi } from 'vitest';

import { ACCOUNTING_REVIEWER, ADMIN } from '../mocks/fixtures';
import { mockDb, server } from '../test/server';
import { getMe, login, logout } from './auth';
import { act, waitFor } from '@testing-library/react';
import { createElement } from 'react';

import { renderWithProviders } from '../test/render';
import { approveDocument, retryDocument, uploadDocument } from './documents';
import { isDocumentRemoved } from './liveUpdates';
import { useDocumentAction } from './useDocumentAction';
import { ApiError, isApiError, isRetryable } from './errors';
import { gqlRequest } from './graphql';
import { restRequest } from './http';
import { onSessionExpired } from './session';
import { NavCountsDocument } from '../components/shell/navCounts.generated';
import type { TypedDocumentNode } from '@graphql-typed-document-node/core';

const NEEDS_REVIEW_INVOICE = '0b8c4aff-1755-571b-afbf-a413d22621a7'; // 06, version 5
const FAILED_SCAN = '7b929e10-06ee-5210-a735-6bea687998e3'; // 09, version 7

function watchSession() {
  const expired = vi.fn();
  const stop = onSessionExpired(expired);
  onTestFinished(stop);
  return expired;
}

async function rejection(promise: Promise<unknown>): Promise<ApiError> {
  try {
    await promise;
  } catch (error) {
    if (error instanceof ApiError) return error;
    throw error;
  }
  throw new Error('expected the call to fail');
}

describe('auth', () => {
  it('getMe answers null without a session and the user with one', async () => {
    expect(await getMe()).toBeNull();
    await login({ email: 'ADMIN@wektra.example', password: 'demo' });
    expect(await getMe()).toEqual(ADMIN);
    await logout();
    expect(await getMe()).toBeNull();
  });

  it('a wrong password is invalid_credentials and does not end a session', async () => {
    const expired = watchSession();
    const error = await rejection(login({ email: 'admin@wektra.example', password: 'nope' }));

    expect(error.status).toBe(401);
    expect(error.code).toBe('invalid_credentials');
    expect(expired).not.toHaveBeenCalled();
  });

  it('validates the login body like the backend (422 with field errors)', async () => {
    const error = await rejection(restRequest('POST', '/api/auth/login', { json: { email: 'a@b.c' } }));

    expect(error.code).toBe('invalid_request');
    expect(error.details.errors).toEqual([{ path: 'password', type: 'missing' }]);
  });
});

describe('REST errors', () => {
  it('any 401 not_authenticated outside the session probe ends the session', async () => {
    const expired = watchSession();
    const error = await rejection(retryDocument(FAILED_SCAN, { version: 7 }));

    expect(error.code).toBe('not_authenticated');
    expect(expired).toHaveBeenCalledOnce();
  });

  it('carries details (version conflict) and the duplicate id', async () => {
    mockDb.signInAs(ADMIN);
    const conflict = await rejection(approveDocument(NEEDS_REVIEW_INVOICE, { version: 4 }));
    expect(conflict).toMatchObject({ status: 409, code: 'document_version_conflict', details: { status: 'NEEDS_REVIEW', version: 5 } });

    const file = new File(['same bytes'], 'a.pdf', { type: 'application/pdf' });
    const first = await uploadDocument(file);
    const duplicate = await rejection(uploadDocument(new File(['same bytes'], 'b.pdf')));
    expect(duplicate).toMatchObject({ status: 409, code: 'duplicate_document', documentId: first.id });
  });

  it('a body outside the contract is unexpected_response (4xx) or internal_error (5xx)', async () => {
    server.use(
      http.get('*/api/odd', () => HttpResponse.text('<html>proxy error</html>', { status: 400 })),
      http.get('*/api/down', () => HttpResponse.text('Bad gateway', { status: 502 })),
    );
    expect((await rejection(restRequest('GET', '/api/odd'))).code).toBe('unexpected_response');
    expect((await rejection(restRequest('GET', '/api/down'))).code).toBe('internal_error');
  });

  it('a request that gets no answer is network_error with status 0', async () => {
    server.use(http.get('*/api/auth/me', () => HttpResponse.error()));
    const error = await rejection(getMe());

    expect(error).toMatchObject({ status: 0, code: 'network_error' });
    expect(isRetryable(error)).toBe(true);
  });

  it('only network and server errors are worth retrying', () => {
    expect(isRetryable(new ApiError({ status: 404, code: 'document_not_found' }))).toBe(false);
    expect(isRetryable(new ApiError({ status: 500, code: 'internal_error' }))).toBe(true);
    expect(isApiError(new Error('x'))).toBe(false);
  });

  it('sends the cookie (same-origin credentials) and JSON headers', async () => {
    const seen: Request[] = [];
    server.use(
      http.post('*/api/probe', ({ request }) => {
        seen.push(request.clone());
        return new HttpResponse(null, { status: 204 });
      }),
    );
    await restRequest('POST', '/api/probe', { json: { a: 1 } });

    expect(seen[0]?.credentials).toBe('same-origin');
    expect(seen[0]?.headers.get('content-type')).toBe('application/json');
    expect(seen[0]?.headers.get('accept')).toBe('application/json');
  });
});

describe('GraphQL', () => {
  it('runs a typed operation against the contract schema', async () => {
    mockDb.signInAs(ADMIN);
    const data = await gqlRequest(NavCountsDocument, {});

    expect(data.documents.statusCounts.map((entry) => entry.status)).toEqual([
      'RECEIVED',
      'TEXT_READY',
      'CLASSIFIED',
      'EXTRACTED',
      'NEEDS_REVIEW',
      'APPROVED',
      'REJECTED',
      'EXPORTED',
      'FAILED',
    ]);
  });

  it('maps extensions.code to an ApiError', async () => {
    mockDb.signInAs(ADMIN);
    const query = parse('query { documents(page: { after: "nonsense" }) { totalCount } }') as TypedDocumentNode<unknown, Record<string, never>>;

    const error = await rejection(gqlRequest(query, {}));

    expect(error.code).toBe('invalid_cursor');
  });

  it('reports a query that does not match the schema as invalid_request', async () => {
    mockDb.signInAs(ADMIN);
    const query = parse('query { documents { noSuchField } }') as TypedDocumentNode<unknown, Record<string, never>>;

    expect((await rejection(gqlRequest(query, {}))).code).toBe('invalid_request');
  });

  it('any other non-2xx with a contract body before GraphQL runs is that error', async () => {
    mockDb.signInAs(ADMIN);
    server.use(
      http.post('*/graphql', () => HttpResponse.json({ code: 'origin_not_allowed' }, { status: 403 }), { once: true }),
      http.post('*/graphql', () => HttpResponse.json({ code: 'internal_error' }, { status: 500 }), { once: true }),
    );
    expect(await rejection(gqlRequest(NavCountsDocument, {}))).toMatchObject({ status: 403, code: 'origin_not_allowed' });
    expect(await rejection(gqlRequest(NavCountsDocument, {}))).toMatchObject({ status: 500, code: 'internal_error' });
  });

  it('a 401 before GraphQL runs ends the session', async () => {
    const expired = watchSession();
    const error = await rejection(gqlRequest(NavCountsDocument, {}));

    expect(error).toMatchObject({ status: 401, code: 'not_authenticated' });
    expect(expired).toHaveBeenCalledOnce();
  });
});

describe('useDocumentAction', () => {
  it('a reviewer who reclassifies a document into another department sees it as removed at once', async () => {
    const actions: { mutate: ReturnType<typeof useDocumentAction>['mutate'] | null } = { mutate: null };
    function Harness() {
      actions.mutate = useDocumentAction().mutate;
      return null;
    }
    renderWithProviders(createElement(Harness), { user: ACCOUNTING_REVIEWER });
    act(() => {
      actions.mutate?.({ action: 'reclassify', id: NEEDS_REVIEW_INVOICE, request: { version: 5, docType: 'customer_email' } });
    });
    await waitFor(() => {
      expect(isDocumentRemoved(NEEDS_REVIEW_INVOICE)).toBe(true);
    });
  });

  it('an admin keeps the document after reclassifying it', async () => {
    const actions: { mutate: ReturnType<typeof useDocumentAction>['mutate'] | null } = { mutate: null };
    const done = vi.fn();
    function Harness() {
      actions.mutate = useDocumentAction({ onSuccess: done }).mutate;
      return null;
    }
    renderWithProviders(createElement(Harness), { user: ADMIN });
    act(() => {
      actions.mutate?.({ action: 'reclassify', id: NEEDS_REVIEW_INVOICE, request: { version: 5, docType: 'customer_email' } });
    });
    await waitFor(() => {
      expect(done).toHaveBeenCalled();
    });
    expect(isDocumentRemoved(NEEDS_REVIEW_INVOICE)).toBe(false);
  });
});
