import type { TypedDocumentNode } from '@graphql-typed-document-node/core';
import { ClientError, GraphQLClient, type RequestOptions, type Variables } from 'graphql-request';

import { ApiError, errorFromBody, isAbortError, isKnownErrorCode } from './errors';
import { apiUrl } from './http';
import { notifySessionExpired } from './session';
import type { ErrorDetails } from './types';

/** A JSON body of a REST-style error (`{"code": ...}`), or null for anything else. */
async function restErrorBody(response: Response): Promise<object | null> {
  try {
    const body = (await response.clone().json()) as unknown;
    return body !== null && typeof body === 'object' && !Array.isArray(body) && 'code' in body ? body : null;
  } catch {
    return null;
  }
}

/**
 * `fetch` for GraphQL. Answers produced before GraphQL runs are not GraphQL responses:
 * HTTP 401 `{"code": "not_authenticated"}` without a session, and any other non-2xx with
 * the contract's `{"code", "details"?}` body (403 `origin_not_allowed`, 500
 * `internal_error`, a proxy's 413...). Those, and network failures, become ApiErrors
 * here. A non-2xx GraphQL response (`{"errors": [...]}`) and every 200 go on to
 * graphql-request, which reports GraphQL errors as ClientError.
 */
const graphqlFetch: typeof fetch = async (input, init) => {
  let response: Response;
  try {
    response = await fetch(input, { ...init, credentials: 'same-origin' });
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw new ApiError({ status: 0, code: 'network_error', cause: error });
  }
  if (response.ok) return response;
  const body = await restErrorBody(response);
  if (body !== null || response.status === 401) {
    const error = errorFromBody(response.status, body);
    if (error.code === 'not_authenticated') notifySessionExpired();
    throw error;
  }
  return response;
};

let client: GraphQLClient | undefined;

function getClient(): GraphQLClient {
  // Created lazily: the endpoint is absolute (see apiUrl), and the origin is only known
  // in the browser (or the test environment).
  client ??= new GraphQLClient(apiUrl('/graphql'), { fetch: graphqlFetch, method: 'POST' });
  return client;
}

function toApiError(error: ClientError): ApiError {
  const first = error.response.errors?.[0];
  const extensions = (first?.extensions ?? {}) as { code?: unknown; details?: ErrorDetails };
  if (isKnownErrorCode(extensions.code)) {
    return new ApiError({
      status: error.response.status,
      code: extensions.code,
      details: extensions.details,
      cause: error,
    });
  }
  return new ApiError({
    status: error.response.status,
    code: error.response.status >= 500 ? 'internal_error' : 'unexpected_response',
    cause: error,
  });
}

/**
 * Runs a typed operation (a `*Document` from a `*.generated.ts` file) and returns its
 * data. Every failure is an ApiError with the contract's code (`extensions.code`).
 *
 *   const data = await gqlRequest(NavCountsDocument, {}, signal);
 */
export async function gqlRequest<TResult, TVariables extends Variables>(
  document: TypedDocumentNode<TResult, TVariables>,
  variables: TVariables,
  signal?: AbortSignal,
): Promise<TResult> {
  try {
    // graphql-request types `variables` as optional only for operations without any; the
    // cast keeps one call shape for both.
    const options = { document, variables, signal } as unknown as RequestOptions<TVariables, TResult>;
    return await getClient().request<TResult, TVariables>(options);
  } catch (error) {
    if (error instanceof ClientError) throw toApiError(error);
    throw error;
  }
}
