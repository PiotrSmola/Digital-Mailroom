import { ApiError, errorFromBody, isAbortError } from './errors';
import { notifySessionExpired } from './session';

/**
 * An absolute URL on the panel's own origin. The API is served there (nginx forwards
 * /api, /graphql and /ws), so paths are relative to the page; resolving them explicitly
 * also works where `fetch` needs absolute URLs (Node in tests).
 */
export function apiUrl(path: string): string {
  return new URL(path, window.location.origin).toString();
}

interface RequestOptions {
  /** A JSON body (sent as application/json). */
  json?: unknown;
  /** Any other body (e.g. FormData for uploads; the browser sets the content type). */
  body?: BodyInit;
  signal?: AbortSignal;
  /**
   * Whether a `401 not_authenticated` ends the session. True everywhere except the
   * session probe (`GET /api/auth/me`), where 401 is the normal "not signed in" answer.
   */
  endsSessionOn401?: boolean;
}

async function readJson(response: Response): Promise<unknown> {
  const text = await response.text();
  if (!text) return null;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return undefined;
  }
}

/**
 * `fetch` with the contract's conventions: same-origin cookie, JSON in and out, and every
 * failure as an `ApiError`. A request that never got an answer is `network_error`
 * (status 0); an aborted request rethrows the AbortError unchanged.
 */
export async function apiFetch(path: string, init: RequestInit = {}, endsSessionOn401 = true): Promise<Response> {
  const headers = new Headers(init.headers);
  if (!headers.has('Accept')) headers.set('Accept', 'application/json');
  let response: Response;
  try {
    response = await fetch(apiUrl(path), {
      ...init,
      // The session is the HttpOnly `dm_session` cookie on this origin.
      credentials: 'same-origin',
      headers,
    });
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw new ApiError({ status: 0, code: 'network_error', cause: error });
  }
  if (!response.ok) {
    const error = errorFromBody(response.status, await readJson(response));
    if (error.code === 'not_authenticated' && endsSessionOn401) notifySessionExpired();
    throw error;
  }
  return response;
}

/** A REST call answering JSON (or nothing: 204 resolves to `undefined`). */
export async function restRequest<T>(
  method: 'GET' | 'POST',
  path: string,
  { json, body, signal, endsSessionOn401 = true }: RequestOptions = {},
): Promise<T> {
  const response = await apiFetch(
    path,
    {
      method,
      signal,
      body: json === undefined ? body : JSON.stringify(json),
      headers: json === undefined ? undefined : { 'Content-Type': 'application/json' },
    },
    endsSessionOn401,
  );
  if (response.status === 204) return undefined as T;
  const data = await readJson(response);
  // Every other success of the contract has a JSON body: empty or not JSON is malformed.
  if (data === undefined || data === null) throw new ApiError({ status: response.status, code: 'unexpected_response' });
  return data as T;
}
