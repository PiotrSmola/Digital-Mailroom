// REST actions on documents (openapi.yaml, tag `documents`). Every action sends the
// `version` the user saw; see useDocumentAction for the conflict handling.
import { restRequest } from './http';
import type {
  ActionResult,
  ApproveRequest,
  DocumentAccepted,
  ReclassifyRequest,
  RejectRequest,
  RetryRequest,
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

export function rejectDocument(id: string, request: RejectRequest): Promise<ActionResult> {
  return restRequest<ActionResult>('POST', documentPath(id, 'reject'), { json: request });
}

export function retryDocument(id: string, request: RetryRequest): Promise<ActionResult> {
  return restRequest<ActionResult>('POST', documentPath(id, 'retry'), { json: request });
}

export function reclassifyDocument(id: string, request: ReclassifyRequest): Promise<ActionResult> {
  return restRequest<ActionResult>('POST', documentPath(id, 'reclassify'), { json: request });
}

/** Where the original file and the page previews live (also given by GraphQL). */
export const documentFileUrl = (id: string): string => `/api/documents/${encodeURIComponent(id)}/file`;
export const documentPageUrl = (id: string, page: number): string =>
  `/api/documents/${encodeURIComponent(id)}/pages/${String(page)}.png`;
