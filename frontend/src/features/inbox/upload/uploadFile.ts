// Upload of one file with progress. The shared `uploadDocument` (api/documents.ts) uses
// fetch, which cannot report upload progress, so the inbox sends the same request
// (`POST /api/documents`, multipart field `file`) with XMLHttpRequest and reads the answer
// with the shared error handling (`errorFromBody`, session expiry).
import { ApiError, errorFromBody } from '../../../api/errors';
import { apiUrl } from '../../../api/http';
import { notifySessionExpired } from '../../../api/session';
import type { DocumentAccepted } from '../../../api/types';

/** `MAX_UPLOAD_BYTES` of the contract (10 MiB). */
export const MAX_UPLOAD_BYTES = 10 * 1024 * 1024;

/** File name extensions the contract accepts (PDF, JPEG, PNG, KSeF XML, e-mail). */
export const ACCEPTED_EXTENSIONS = ['pdf', 'jpg', 'jpeg', 'png', 'xml', 'eml'] as const;
const ACCEPTED_TYPES = ['application/pdf', 'image/jpeg', 'image/png', 'application/xml', 'text/xml', 'message/rfc822'];

/** The `accept` attribute of the file input. */
export const ACCEPT_ATTRIBUTE = [...ACCEPTED_EXTENSIONS.map((extension) => `.${extension}`), ...ACCEPTED_TYPES].join(',');

/**
 * What the server would refuse anyway, checked before sending: an empty file, one over the
 * size limit, or one that is neither an accepted type nor has an accepted extension. The
 * server decides the type from the content, so this only catches the obvious cases; the
 * codes are the server's, so the messages are the same either way.
 */
export function precheckFile(file: File): ApiError | null {
  if (file.size === 0) return new ApiError({ status: 0, code: 'empty_file' });
  if (file.size > MAX_UPLOAD_BYTES) {
    return new ApiError({ status: 0, code: 'file_too_large', details: { maxBytes: MAX_UPLOAD_BYTES } });
  }
  const extension = /\.([^.]+)$/.exec(file.name)?.[1]?.toLowerCase() ?? '';
  const knownExtension = (ACCEPTED_EXTENSIONS as readonly string[]).includes(extension);
  const knownType = ACCEPTED_TYPES.includes(file.type);
  if (!knownExtension && !knownType) return new ApiError({ status: 0, code: 'unsupported_file_type' });
  return null;
}

function parseJson(text: string): unknown {
  if (!text) return null;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return undefined;
  }
}

interface UploadOptions {
  /** Called with the share sent so far, 0..1. */
  onProgress?: (fraction: number) => void;
  signal?: AbortSignal;
}

/**
 * `POST /api/documents` with one file. Resolves with `{id, status}` (202); rejects with an
 * `ApiError` (`duplicate_document` carries `documentId`), or with an `AbortError` when
 * `signal` aborts.
 */
export function uploadFile(file: File, { onProgress, signal }: UploadOptions = {}): Promise<DocumentAccepted> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException('The upload was cancelled.', 'AbortError'));
      return;
    }
    const xhr = new XMLHttpRequest();
    const onAbortSignal = () => {
      xhr.abort();
    };
    const done = () => {
      signal?.removeEventListener('abort', onAbortSignal);
    };

    xhr.open('POST', apiUrl('/api/documents'));
    xhr.setRequestHeader('Accept', 'application/json');
    xhr.upload.addEventListener('progress', (event) => {
      if (event.lengthComputable && event.total > 0) onProgress?.(Math.min(1, event.loaded / event.total));
    });
    xhr.addEventListener('load', () => {
      done();
      const body = parseJson(xhr.responseText);
      if (xhr.status >= 200 && xhr.status < 300) {
        if (body && typeof body === 'object' && 'id' in body) {
          onProgress?.(1);
          resolve(body as DocumentAccepted);
        } else {
          reject(new ApiError({ status: xhr.status, code: 'unexpected_response' }));
        }
        return;
      }
      const error = errorFromBody(xhr.status, body);
      if (error.code === 'not_authenticated') notifySessionExpired();
      reject(error);
    });
    xhr.addEventListener('error', () => {
      done();
      reject(new ApiError({ status: 0, code: 'network_error' }));
    });
    xhr.addEventListener('abort', () => {
      done();
      reject(new DOMException('The upload was cancelled.', 'AbortError'));
    });
    signal?.addEventListener('abort', onAbortSignal);

    const form = new FormData();
    form.append('file', file, file.name);
    xhr.send(form);
  });
}
