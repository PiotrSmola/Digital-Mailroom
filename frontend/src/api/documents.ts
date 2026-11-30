// REST actions on documents (openapi.yaml, tag `documents`). Every action sends the
// `version` the user saw; see useDocumentAction for the conflict handling.
import { apiFetch, restRequest } from './http';
import type {
  ActionResult,
  ApproveRequest,
  DocumentAccepted,
  ReclassifyRequest,
  RejectRequest,
  RetryRequest,
  ReviewAssignmentRequest,
  ValidateRequest,
  ValidationResult,
} from './types';

function documentPath(id: string, action: string): string {
  return `/api/documents/${encodeURIComponent(id)}/${action}`;
}

/** `POST /api/documents`: one file; `202` with the new id, `409 duplicate_document` with the old one. */
export function uploadDocument(file: File, signal?: AbortSignal): Promise<DocumentAccepted> {
  const form = new FormData();
  form.append('file', file, file.name);
  return restRequest<DocumentAccepted>('POST', '/api/documents', { body: form, signal });
}

export function approveDocument(id: string, request: ApproveRequest): Promise<ActionResult> {
  return restRequest<ActionResult>('POST', documentPath(id, 'approve'), { json: request });
}

export function assignDocumentReview(id: string, request: ReviewAssignmentRequest): Promise<ActionResult> {
  return restRequest<ActionResult>('POST', documentPath(id, 'assignment'), { json: request });
}

/**
 * `POST /api/documents/{id}/validate`: the findings and field states the rules give for
 * the corrected invoice, without saving anything. Call it before the confirmation of
 * "approve with corrections"; approving the same data stores exactly this result
 * (`Document.finalFindings`, `finalFieldStates`). `422 invalid_document_data` carries
 * field errors like approve does.
 */
export function validateDocumentData(id: string, request: ValidateRequest, signal?: AbortSignal): Promise<ValidationResult> {
  return restRequest<ValidationResult>('POST', documentPath(id, 'validate'), { json: request, signal });
}

export function rejectDocument(id: string, request: RejectRequest): Promise<ActionResult> {
  return restRequest<ActionResult>('POST', documentPath(id, 'reject'), { json: request });
}

export function retryDocument(id: string, request: RetryRequest): Promise<ActionResult> {
  return restRequest<ActionResult>('POST', documentPath(id, 'retry'), { json: request });
}

export function reclassifyDocument(id: string, request: ReclassifyRequest): Promise<ActionResult> {
  return restRequest<ActionResult>('POST', documentPath(id, 'reclassify'), { json: request });
}

/**
 * The original file as text, for KSeF XML: the server always sends XML as an attachment
 * (`Content-Disposition: attachment`, `nosniff`), so it is never opened in a frame or a
 * tab; the panel fetches it and shows the text in a `<pre>`. `url` is `Document.file.url`.
 * Failures are ApiErrors like every other call (`document_not_found`, `network_error`).
 */
export async function fetchDocumentText(url: string, signal?: AbortSignal): Promise<string> {
  const response = await apiFetch(url, { signal, headers: { Accept: 'application/xml, text/plain;q=0.9, */*;q=0.1' } });
  return response.text();
}

/** Where the original file and the page previews live (also given by GraphQL). */
export const documentFileUrl = (id: string): string => `/api/documents/${encodeURIComponent(id)}/file`;
export const documentPageUrl = (id: string, page: number): string =>
  `/api/documents/${encodeURIComponent(id)}/pages/${String(page)}.png`;
