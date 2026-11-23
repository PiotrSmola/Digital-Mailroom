import type { TypedDocumentNode } from '@graphql-typed-document-node/core';
import { ClientError, GraphQLClient, type RequestOptions, type Variables } from 'graphql-request';

import { ApiError, errorFromBody, isKnownErrorCode } from './errors';
import { apiUrl } from './http';
import { notifySessionExpired } from './session';
import type { ErrorDetails } from './types';

/**
 * `fetch` for GraphQL: a request without a session is answered with HTTP 401
 * `{"code": "not_authenticated"}` before GraphQL runs, which is not a GraphQL response;
 * turn it (and network failures) into an ApiError here. Everything else goes to
 * graphql-request, which reports GraphQL errors as ClientError.
 */
const graphqlFetch: typeof fetch = async (input, init) => {
  let response: Response;
  try {
    response = await fetch(input, { ...init, credentials: 'same-origin' });
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error;
    throw new ApiError({ status: 0, code: 'network_error', cause: error });
  }
  if (response.status === 401) {
    const error = errorFromBody(401, await response.json().catch(() => null));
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
