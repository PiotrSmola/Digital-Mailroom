import {
  CLIENT_ERROR_CODES,
  ERROR_CODES,
  type ClientErrorCode,
  type ErrorBody,
  type ErrorCode,
  type ErrorDetails,
} from './types';

export type ApiErrorCode = ErrorCode | ClientErrorCode;

interface ApiErrorInit {
  /** HTTP status; 0 when no response arrived. */
  status: number;
  code: ApiErrorCode;
  details?: ErrorDetails;
  /** `duplicate_document`: the document that has the same bytes. */
  documentId?: string;
  cause?: unknown;
}

/**
 * Every failure of a REST or GraphQL call, as the contract's `{code, details}` pair. Views
 * translate `code` (contract namespace, `errors.codes.<code>`) and never show `message`,
 * which is for developers only.
 */
export class ApiError extends Error {
  readonly status: number;
  readonly code: ApiErrorCode;
  readonly details: ErrorDetails;
  readonly documentId: string | undefined;

  constructor({ status, code, details, documentId, cause }: ApiErrorInit) {
    super(`API error ${code} (HTTP ${String(status)})`, { cause });
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.details = details ?? {};
    this.documentId = documentId;
  }
}

export function isApiError(error: unknown, code?: ApiErrorCode): error is ApiError {
  return error instanceof ApiError && (code === undefined || error.code === code);
}

export function isKnownErrorCode(value: unknown): value is ApiErrorCode {
  return (
    ERROR_CODES.includes(value as ErrorCode) || CLIENT_ERROR_CODES.includes(value as ClientErrorCode)
  );
}

/**
 * Whether `error` is the abort of a request (AbortController). Checked by name: the
 * DOMException class differs between environments (jsdom, Node, browsers).
 */
export function isAbortError(error: unknown): boolean {
  return error !== null && typeof error === 'object' && (error as { name?: unknown }).name === 'AbortError';
}

/** Reads an error body; anything outside the contract becomes `unexpected_response`. */
export function errorFromBody(status: number, body: unknown): ApiError {
  if (body !== null && typeof body === 'object' && 'code' in body) {
    const { code, details, id } = body as Partial<ErrorBody> & { code: unknown };
    if (isKnownErrorCode(code)) {
      return new ApiError({
        status,
        code,
        details: details ?? undefined,
        documentId: typeof id === 'string' ? id : undefined,
      });
    }
  }
  return new ApiError({ status, code: status >= 500 ? 'internal_error' : 'unexpected_response' });
}

/**
 * Whether retrying the same request can help: network failures and server errors may,
 * a 4xx answer (wrong input, missing, conflict, not signed in) never does.
 */
export function isRetryable(error: unknown): boolean {
  if (!(error instanceof ApiError)) return true;
  return error.status === 0 || error.status >= 500;
}
