// QA: gaps in the REST and GraphQL clients, the error mapping, query keys and the query
// client's retry policy (see api.test.ts for the happy paths).
import type { TypedDocumentNode } from '@graphql-typed-document-node/core';
import { QueryClient } from '@tanstack/react-query';
import { parse } from 'graphql';
import { http, HttpResponse } from 'msw';
import { describe, expect, it, onTestFinished, vi } from 'vitest';

import { NavCountsDocument } from '../components/shell/navCounts.generated';
import { ADMIN } from '../mocks/fixtures';
import { mockDb, server } from '../test/server';
import { getMe, login, logout } from './auth';
import { approveDocument, rejectDocument, reclassifyDocument, retryDocument, uploadDocument } from './documents';
import { ApiError, errorFromBody, isApiError, isKnownErrorCode, isRetryable } from './errors';
import { gqlRequest } from './graphql';
import { apiFetch, restRequest } from './http';
import { createQueryClient } from './queryClient';
import { queryKeys } from './queryKeys';
import { onSessionExpired } from './session';
import { CLIENT_ERROR_CODES, ERROR_CODES } from './types';

const ID = '0b8c4aff-1755-571b-afbf-a413d22621a7';

function watchSession() {
  const expired = vi.fn();
  onTestFinished(onSessionExpired(expired));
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

const query = (source: string) => parse(source) as TypedDocumentNode<unknown, Record<string, never>>;

describe('errorFromBody', () => {
  it('keeps code, details and the duplicate id of a contract body, whatever the status', () => {
    const error = errorFromBody(409, { code: 'duplicate_document', id: ID });
    expect(error).toMatchObject({ status: 409, code: 'duplicate_document', documentId: ID, details: {} });
    expect(errorFromBody(422, { code: 'invalid_request', details: { errors: [{ path: 'a', type: 'missing' }] } }).details).toEqual({
      errors: [{ path: 'a', type: 'missing' }],
    });
    // A contract code on a 5xx is still that code (a proxy cannot invent one).
    expect(errorFromBody(503, { code: 'internal_error' }).code).toBe('internal_error');
  });

  it.each([
    ['null', null],
    ['a string', 'code'],
    ['an array', [{ code: 'internal_error' }]],
    ['a number', 7],
    ['an object without code', { message: 'nope' }],
    ['an unknown code', { code: 'teapot' }],
    ['a non-string code', { code: 404 }],
  ])('%s is unexpected_response on a 4xx and internal_error on a 5xx', (_name, body) => {
    expect(errorFromBody(400, body).code).toBe('unexpected_response');
    expect(errorFromBody(500, body).code).toBe('internal_error');
  });

  it('tolerates details: null and a non-string id', () => {
    const error = errorFromBody(404, { code: 'document_not_found', details: null, id: 5 });
    expect(error.details).toEqual({});
    expect(error.documentId).toBeUndefined();
  });

  it('knows every contract code and client code, and nothing else', () => {
    for (const code of [...ERROR_CODES, ...CLIENT_ERROR_CODES]) expect(isKnownErrorCode(code)).toBe(true);
    expect(isKnownErrorCode('NOT_AUTHENTICATED')).toBe(false);
    expect(isKnownErrorCode(undefined)).toBe(false);
    expect(isKnownErrorCode({})).toBe(false);
  });

  it('isApiError narrows by code', () => {
    const error = new ApiError({ status: 404, code: 'document_not_found' });
    expect(isApiError(error, 'document_not_found')).toBe(true);
    expect(isApiError(error, 'forbidden')).toBe(false);
    expect(isApiError({ code: 'document_not_found' })).toBe(false);
  });
});

describe('REST client', () => {
  it('answers 204 with undefined and never parses a body', async () => {
    server.use(http.post('*/api/nothing', () => new HttpResponse(null, { status: 204 })));
    expect(await restRequest('POST', '/api/nothing')).toBeUndefined();
  });

  it('a 2xx with a body that is not JSON is unexpected_response (never the raw text)', async () => {
    server.use(http.get('*/api/html', () => HttpResponse.text('<html>captive portal</html>')));
    const error = await rejection(restRequest('GET', '/api/html'));
    expect(error).toMatchObject({ status: 200, code: 'unexpected_response' });
  });

  it('a 200 with an empty body is unexpected_response', async () => {
    server.use(http.get('*/api/empty', () => new HttpResponse(null, { status: 200 })));
    await expect(restRequest('GET', '/api/empty')).rejects.toMatchObject({ code: 'unexpected_response' });
  });

  it('an error answer with an empty body is unexpected_response / internal_error', async () => {
    server.use(
      http.get('*/api/e4', () => new HttpResponse(null, { status: 418 })),
      http.get('*/api/e5', () => new HttpResponse(null, { status: 500 })),
    );
    expect((await rejection(restRequest('GET', '/api/e4'))).code).toBe('unexpected_response');
    expect((await rejection(restRequest('GET', '/api/e5'))).code).toBe('internal_error');
  });

  it('keeps the original failure as the cause of a network error', async () => {
    server.use(http.get('*/api/down', () => HttpResponse.error()));
    const error = await rejection(restRequest('GET', '/api/down'));
    expect(error.status).toBe(0);
    expect(error.cause).toBeInstanceOf(Error);
  });

  it('rethrows an aborted request unchanged (not as network_error) and does not end the session', async () => {
    const expired = watchSession();
    const controller = new AbortController();
    const pending = restRequest('GET', '/api/auth/me', { signal: controller.signal });
    controller.abort();
    await expect(pending).rejects.toSatisfy((error: unknown) => !(error instanceof ApiError) && (error as Error).name === 'AbortError');
    expect(expired).not.toHaveBeenCalled();
  });

  it('a 401 that is not a contract body does not end the session', async () => {
    const expired = watchSession();
    server.use(http.get('*/api/proxy', () => HttpResponse.text('Unauthorized', { status: 401 })));
    const error = await rejection(restRequest('GET', '/api/proxy'));
    expect(error.code).toBe('unexpected_response');
    expect(expired).not.toHaveBeenCalled();
  });

  it('only not_authenticated ends the session: invalid_credentials on another endpoint does not', async () => {
    const expired = watchSession();
    server.use(http.get('*/api/other', () => HttpResponse.json({ code: 'invalid_credentials' }, { status: 401 })));
    await rejection(restRequest('GET', '/api/other'));
    expect(expired).not.toHaveBeenCalled();
  });

  it('the session probe, login and logout never end the session on 401', async () => {
    const expired = watchSession();
    server.use(http.post('*/api/auth/logout', () => HttpResponse.json({ code: 'not_authenticated' }, { status: 401 })));
    expect(await getMe()).toBeNull();
    await rejection(logout());
    await rejection(login({ email: 'x@y.z', password: 'bad' }));
    expect(expired).not.toHaveBeenCalled();
  });

  it('getMe passes a server error through instead of reading it as "signed out"', async () => {
    server.use(http.get('*/api/auth/me', () => HttpResponse.json({ code: 'internal_error' }, { status: 500 })));
    expect(await rejection(getMe())).toMatchObject({ status: 500, code: 'internal_error' });
    server.use(http.get('*/api/auth/me', () => HttpResponse.error()));
    expect(await rejection(getMe())).toMatchObject({ code: 'network_error' });
  });

  it('login sends exactly {email, password} as JSON and nothing else', async () => {
    let seen: unknown;
    server.use(
      http.post('*/api/auth/login', async ({ request }) => {
        seen = await request.json();
        return HttpResponse.json(ADMIN);
      }),
    );
    await login({ email: 'a@b.pl', password: ' keep spaces ' });
    expect(seen).toEqual({ email: 'a@b.pl', password: ' keep spaces ' });
  });

  it('every action posts JSON with the version the caller passed, to the encoded id', async () => {
    const seen: { url: string; body: unknown; type: string | null; credentials: string }[] = [];
    server.use(
      http.post('*/api/documents/:id/:action', async ({ request }) => {
        seen.push({
          url: new URL(request.url).pathname,
          body: await request.json(),
          type: request.headers.get('content-type'),
          credentials: request.credentials,
        });
        return HttpResponse.json({ id: ID, status: 'APPROVED', version: 2, department: null, resumedStage: null });
      }),
    );
    await approveDocument('a/b c', { version: 3 });
    await rejectDocument(ID, { version: 4, reason: 'illegible' });
    await retryDocument(ID, { version: 5 });
    await reclassifyDocument(ID, { version: 6, docType: 'invoice' });

    expect(seen.map((call) => call.url)).toEqual([
      '/api/documents/a%2Fb%20c/approve',
      `/api/documents/${ID}/reject`,
      `/api/documents/${ID}/retry`,
      `/api/documents/${ID}/reclassify`,
    ]);
    expect(seen.map((call) => (call.body as { version: number }).version)).toEqual([3, 4, 5, 6]);
    for (const call of seen) {
      expect(call.type).toBe('application/json');
      expect(call.credentials).toBe('same-origin');
    }
  });

  it('upload sends one multipart `file` part and leaves the content type (boundary) to the browser', async () => {
    mockDb.signInAs(ADMIN);
    let contentType: string | null = null;
    let field: FormDataEntryValue | null = null;
    server.use(
      http.post('*/api/documents', async ({ request }) => {
        contentType = request.headers.get('content-type');
        field = (await request.formData()).get('file');
        return HttpResponse.json({ id: ID, status: 'RECEIVED' }, { status: 202 });
      }),
    );
    await uploadDocument(new File(['abc'], 'skan.pdf', { type: 'application/pdf' }));

    expect(contentType).toMatch(/^multipart\/form-data; boundary=/);
    expect((field as unknown as File).name).toBe('skan.pdf');
  });

  it('apiFetch keeps a caller-set Accept header and sets JSON otherwise', async () => {
    const accepts: (string | null)[] = [];
    server.use(
      http.get('*/api/accept', ({ request }) => {
        accepts.push(request.headers.get('accept'));
        return new HttpResponse(null, { status: 204 });
      }),
    );
    await apiFetch('/api/accept');
    await apiFetch('/api/accept', { headers: { Accept: 'image/png' } });
    expect(accepts).toEqual(['application/json', 'image/png']);
  });
});

describe('GraphQL client', () => {
  it('posts JSON with the cookie to /graphql', async () => {
    mockDb.signInAs(ADMIN);
    let seen: { method: string; type: string | null; credentials: string } | undefined;
    server.events.on('request:start', ({ request }) => {
      if (new URL(request.url).pathname === '/graphql') {
        seen = { method: request.method, type: request.headers.get('content-type'), credentials: request.credentials };
      }
    });
    onTestFinished(() => {
      server.events.removeAllListeners();
    });
    await gqlRequest(NavCountsDocument, {});

    expect(seen).toEqual({ method: 'POST', type: 'application/json', credentials: 'same-origin' });
  });

  it('a network failure is network_error with status 0', async () => {
    server.use(http.post('*/graphql', () => HttpResponse.error()));
    expect(await rejection(gqlRequest(NavCountsDocument, {}))).toMatchObject({ status: 0, code: 'network_error' });
  });

  it('a 5xx without JSON is internal_error', async () => {
    server.use(http.post('*/graphql', () => HttpResponse.text('Bad gateway', { status: 502 })));
    const error = await rejection(gqlRequest(NavCountsDocument, {}));
    expect(error.code).toBe('internal_error');
    expect(isRetryable(error)).toBe(true);
  });

  it('carries extensions.details and the code of the first error', async () => {
    server.use(
      http.post('*/graphql', () =>
        HttpResponse.json({
          data: null,
          errors: [
            { message: 'x', extensions: { code: 'invalid_request', details: { errors: [{ path: 'page.first', type: 'less_than_equal' }] } } },
            { message: 'y', extensions: { code: 'internal_error' } },
          ],
        }),
      ),
    );
    const error = await rejection(gqlRequest(NavCountsDocument, {}));
    expect(error.code).toBe('invalid_request');
    expect(error.details.errors).toEqual([{ path: 'page.first', type: 'less_than_equal' }]);
  });

  it('an error without a (known) code is unexpected_response, and is not retryable on a 200', async () => {
    server.use(http.post('*/graphql', () => HttpResponse.json({ data: null, errors: [{ message: 'boom', extensions: { code: 'teapot' } }] })));
    const error = await rejection(gqlRequest(NavCountsDocument, {}));
    expect(error.code).toBe('unexpected_response');
    expect(isRetryable(error)).toBe(false);
  });

  it('partial data with errors is still a failure (no half-rendered pages)', async () => {
    server.use(
      http.post('*/graphql', () =>
        HttpResponse.json({ data: { documents: null }, errors: [{ message: 'x', extensions: { code: 'invalid_cursor' } }] }),
      ),
    );
    expect((await rejection(gqlRequest(NavCountsDocument, {}))).code).toBe('invalid_cursor');
  });

  it('a 401 that is not a contract body is not a session end', async () => {
    const expired = watchSession();
    server.use(http.post('*/graphql', () => HttpResponse.text('nope', { status: 401 })));
    const error = await rejection(gqlRequest(NavCountsDocument, {}));
    expect(error.code).toBe('unexpected_response');
    expect(expired).not.toHaveBeenCalled();
  });

  it('an aborted query rethrows the abort, not an ApiError', async () => {
    mockDb.signInAs(ADMIN);
    const controller = new AbortController();
    const pending = gqlRequest(query('query { me { id } }'), {}, controller.signal);
    controller.abort();
    await expect(pending).rejects.toSatisfy((error: unknown) => !(error instanceof ApiError));
  });
});

describe('query keys', () => {
  it('are stable: the same inputs give equal keys, different variables different ones', () => {
    expect(queryKeys.documents.list({ page: { first: 25 } })).toEqual(queryKeys.documents.list({ page: { first: 25 } }));
    expect(queryKeys.documents.list({ page: { first: 25 } })).not.toEqual(queryKeys.documents.list({ page: { first: 50 } }));
    expect(queryKeys.documents.detail('a')).not.toEqual(queryKeys.documents.detail('b'));
    expect(queryKeys.stats.range({ from: '2026-11-01', to: '2026-11-23' })).toEqual(queryKeys.stats.range({ from: '2026-11-01', to: '2026-11-23' }));
  });

  it('all are JSON values, so they hash and serialise predictably', () => {
    const keys = [
      queryKeys.me,
      queryKeys.documents.all,
      queryKeys.documents.lists,
      queryKeys.documents.list({ filter: { status: ['FAILED'] } }),
      queryKeys.documents.navCounts,
      queryKeys.documents.details,
      queryKeys.documents.detail(ID),
      queryKeys.failed.all,
      queryKeys.failed.list({}),
      queryKeys.stats.all,
      queryKeys.stats.range({ from: 'a', to: 'b' }),
    ];
    for (const key of keys) expect(JSON.parse(JSON.stringify(key))).toEqual(key);
  });

  it('prefixes match what live invalidation relies on', () => {
    const startsWith = (key: readonly unknown[], prefix: readonly unknown[]) =>
      prefix.every((part, index) => JSON.stringify(key[index]) === JSON.stringify(part));
    expect(startsWith(queryKeys.documents.list({}), queryKeys.documents.lists)).toBe(true);
    expect(startsWith(queryKeys.documents.navCounts, queryKeys.documents.lists)).toBe(true);
    expect(startsWith(queryKeys.documents.detail(ID), queryKeys.documents.details)).toBe(true);
    expect(startsWith(queryKeys.documents.detail(ID), queryKeys.documents.lists)).toBe(false);
    expect(startsWith(queryKeys.failed.list({}), queryKeys.failed.all)).toBe(true);
    expect(startsWith(queryKeys.stats.range({ from: 'a', to: 'b' }), queryKeys.stats.all)).toBe(true);
    expect(startsWith(queryKeys.me, queryKeys.documents.all)).toBe(false);
  });

  it('invalidating the list prefix reaches lists and nav counts but not the detail or the session', async () => {
    const client = new QueryClient();
    client.setQueryData(queryKeys.documents.list({ a: 1 }), 1);
    client.setQueryData(queryKeys.documents.navCounts, 1);
    client.setQueryData(queryKeys.documents.detail(ID), 1);
    client.setQueryData(queryKeys.me, 1);
    await client.invalidateQueries({ queryKey: queryKeys.documents.lists });
    const stale = (key: readonly unknown[]) => client.getQueryState(key)?.isInvalidated;
    expect(stale(queryKeys.documents.list({ a: 1 }))).toBe(true);
    expect(stale(queryKeys.documents.navCounts)).toBe(true);
    expect(stale(queryKeys.documents.detail(ID))).toBe(false);
    expect(stale(queryKeys.me)).toBe(false);
  });
});

describe('query client', () => {
  const retry = (error: unknown, failureCount: number): boolean => {
    const option = createQueryClient().getDefaultOptions().queries?.retry;
    if (typeof option !== 'function') throw new Error('retry must be a function');
    return option(failureCount, error as Error);
  };

  it('retries network and server errors at most twice, and never a 4xx', () => {
    const network = new ApiError({ status: 0, code: 'network_error' });
    expect([0, 1, 2, 3].map((count) => retry(network, count))).toEqual([true, true, false, false]);
    expect(retry(new ApiError({ status: 500, code: 'internal_error' }), 0)).toBe(true);
    for (const status of [400, 401, 403, 404, 409, 422]) {
      expect(retry(new ApiError({ status, code: 'unexpected_response' }), 0)).toBe(false);
    }
  });

  it('never retries a mutation (an action must not run twice)', () => {
    expect(createQueryClient().getDefaultOptions().mutations?.retry).toBe(false);
  });
});
