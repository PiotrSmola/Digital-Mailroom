// Mock Service Worker handlers implementing contract v1 over the in-memory MockDb:
// REST (/api), GraphQL (/graphql) and the live-updates WebSocket (/ws). The same handlers
// serve the dev server with VITE_API_MOCKS=1 (browser.ts) and the tests (src/test/server.ts).
import type { GraphQLFormattedError } from 'graphql';
import { delay, http, HttpResponse, ws, type AnyHandler } from 'msw';

import type {
  ApproveRequest,
  DocumentEvent,
  ReclassifyRequest,
  RejectRequest,
  RetryRequest,
  ReviewAssignmentRequest,
  User,
  ValidateRequest,
  WsHello,
} from '../api/types';
import { MockApiError, type DocumentChange, type MockDb } from './db';
import { exportInvoices } from './exports';
import { executeGraphql, type GraphqlRequestBody } from './graphql';
import { documentFile, pagePreview } from './previews';
import { canSee } from './scope';
import { validateAgainst } from './validate';

/** Server ping interval of the mocked socket (the contract's 25 s). */
export const HEARTBEAT_SECONDS = 25;

function errorResponse(error: unknown): Response {
  if (error instanceof MockApiError) return HttpResponse.json(error.body, { status: error.status, headers: error.headers });
  console.error('[mock api] unexpected error', error);
  return HttpResponse.json({ code: 'internal_error' }, { status: 500 });
}

async function readJson(request: Request): Promise<unknown> {
  const text = await request.text();
  if (!text) return undefined;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    throw new MockApiError(422, 'invalid_request', { errors: [{ path: '', type: 'json_invalid' }] });
  }
}

/** Parses and validates a JSON body against an OpenAPI schema (422 `invalid_request`). */
async function body<T>(request: Request, schemaName: string, required: boolean): Promise<T> {
  const value = await readJson(request);
  if (value === undefined) {
    if (required) throw new MockApiError(422, 'invalid_request', { errors: [{ path: '', type: 'missing' }] });
    return {} as T;
  }
  const errors = validateAgainst(schemaName, value);
  // The invoice inside `approve` and `validate` is checked by the action
  // (invalid_document_data, paths relative to `data`); a missing `data` stays a request error.
  const ownsData = schemaName === 'ApproveRequest' || schemaName === 'ValidateRequest';
  const own = ownsData ? errors.filter((error) => !/^data[.[]/.test(error.path)) : errors;
  if (own.length) throw new MockApiError(422, 'invalid_request', { errors: own });
  return value as T;
}

async function sha256Hex(bytes: ArrayBuffer): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', bytes);
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, '0')).join('');
}

function eventFor(user: User, change: DocumentChange): DocumentEvent | null {
  const { after, before } = change;
  const visibleAfter = canSee(user, after);
  if (change.kind === 'created') {
    return visibleAfter
      ? { type: 'document.created', id: after.id, status: after.status, department: after.department ?? null, at: change.at, version: after.version, assignmentVersion: after.assignmentVersion }
      : null;
  }
  if (visibleAfter) {
    return {
      type: 'document.status_changed',
      id: after.id,
      status: after.status,
      department: after.department ?? null,
      at: change.at,
      version: after.version,
      assignmentVersion: after.assignmentVersion,
    };
  }
  if (before && canSee(user, before)) {
    return { type: 'document.removed', id: after.id, at: change.at, version: after.version, assignmentVersion: after.assignmentVersion };
  }
  return null;
}

export function createHandlers(db: MockDb): AnyHandler[] {
  /** Wraps a resolver: latency, then contract errors as JSON responses. */
  const handle =
    <A extends { request: Request; params: Record<string, string | readonly string[] | undefined> }>(
      resolver: (info: A) => Promise<Response> | Response,
    ) =>
    async (info: A): Promise<Response> => {
      if (db.options.latency > 0) await delay(db.options.latency);
      try {
        return await resolver(info);
      } catch (error) {
        return errorResponse(error);
      }
    };

  const idOf = (params: Record<string, string | readonly string[] | undefined>): string => String(params.id);

  const live = ws.link(/\/ws$/);

  return [
    // ------------------------------------------------------------------- auth
    http.post(
      '*/api/auth/login',
      handle(async ({ request }) => {
        const credentials = await body<{ email: string; password: string }>(request, 'LoginRequest', true);
        return HttpResponse.json(db.login(credentials.email, credentials.password));
      }),
    ),
    http.post(
      '*/api/auth/logout',
      handle(() => {
        db.logout();
        return new HttpResponse(null, { status: 204 });
      }),
    ),
    http.get(
      '*/api/auth/me',
      handle(() => HttpResponse.json(db.requireUser())),
    ),

    // -------------------------------------------------------------- documents
    http.post(
      '*/api/documents',
      handle(async ({ request }) => {
        const user = db.requireUser();
        let form: FormData;
        try {
          form = await request.formData();
        } catch {
          throw new MockApiError(400, 'invalid_upload');
        }
        const files = form.getAll('file');
        if (files.length === 0) throw new MockApiError(400, 'missing_file');
        if (files.length > 1) throw new MockApiError(400, 'invalid_upload');
        const file = files[0];
        if (!(file instanceof Blob)) throw new MockApiError(400, 'missing_file');
        const name = file instanceof File && file.name ? file.name : 'upload';
        const document = db.upload(user, {
          name,
          type: file.type,
          size: file.size,
          sha256: await sha256Hex(await file.arrayBuffer()),
        });
        return HttpResponse.json({ id: document.id, status: document.status }, { status: 202 });
      }),
    ),
    http.post(
      '*/api/documents/:id/assignment',
      handle(async ({ request, params }) => {
        const user = db.requireUser();
        const payload = await body<ReviewAssignmentRequest>(request, 'ReviewAssignmentRequest', true);
        return HttpResponse.json(db.assignReview(user, idOf(params), payload));
      }),
    ),
    http.post(
      '*/api/documents/:id/approve',
      handle(async ({ request, params }) => {
        const user = db.requireUser();
        const payload = await body<ApproveRequest>(request, 'ApproveRequest', false);
        return HttpResponse.json(db.approve(user, idOf(params), payload));
      }),
    ),
    http.post(
      '*/api/documents/:id/validate',
      handle(async ({ request, params }) => {
        const user = db.requireUser();
        const payload = await body<ValidateRequest>(request, 'ValidateRequest', true);
        return HttpResponse.json(db.validate(user, idOf(params), payload));
      }),
    ),
    http.post(
      '*/api/documents/:id/reject',
      handle(async ({ request, params }) => {
        const user = db.requireUser();
        const payload = await body<RejectRequest>(request, 'RejectRequest', true);
        return HttpResponse.json(db.reject(user, idOf(params), payload));
      }),
    ),
    http.post(
      '*/api/documents/:id/retry',
      handle(async ({ request, params }) => {
        const user = db.requireUser();
        const payload = await body<RetryRequest>(request, 'RetryRequest', false);
        return HttpResponse.json(db.retry(user, idOf(params), payload), { status: 202 });
      }),
    ),
    http.post(
      '*/api/documents/:id/reclassify',
      handle(async ({ request, params }) => {
        const user = db.requireUser();
        const payload = await body<ReclassifyRequest>(request, 'ReclassifyRequest', true);
        return HttpResponse.json(db.reclassify(user, idOf(params), payload), { status: 202 });
      }),
    ),
    http.get(
      '*/api/documents/:id/file',
      handle(({ request, params }) => {
        const document = db.findVisible(db.requireUser(), idOf(params));
        return documentFile(document, new URL(request.url).searchParams.get('download') === '1');
      }),
    ),
    http.get(
      '*/api/documents/:id/pages/:page',
      handle(({ params }) => {
        const document = db.findVisible(db.requireUser(), idOf(params));
        const number = Number(/^(\d+)\.png$/.exec(String(params.page))?.[1]);
        if (!document.pages.some((page) => page.number === number)) throw new MockApiError(404, 'page_not_found');
        return pagePreview(document, number);
      }),
    ),

    // ---------------------------------------------------------------- exports
    http.get(
      '*/api/exports/invoices.csv',
      handle(({ request }) => exportInvoices(db, request, 'csv')),
    ),
    http.get(
      '*/api/exports/invoices.xml',
      handle(({ request }) => exportInvoices(db, request, 'xml')),
    ),

    // ---------------------------------------------------------------- GraphQL
    http.post(
      '*/graphql',
      handle(async ({ request }) => {
        const user = db.requireUser();
        const payload = ((await readJson(request)) ?? {}) as GraphqlRequestBody;
        const result = await executeGraphql(db, user, payload);
        const errors = result.errors?.map((error): GraphQLFormattedError => {
          const formatted = error.toJSON();
          if (formatted.extensions?.code) return formatted;
          // Schema validation errors carry no code: the backend reports them as
          // invalid_request. Anything a resolver threw unexpectedly is internal_error.
          const code = error.originalError ? 'internal_error' : 'invalid_request';
          return { ...formatted, extensions: { ...formatted.extensions, code } };
        });
        return HttpResponse.json({ ...result, ...(errors ? { errors } : {}) });
      }),
    ),

    // -------------------------------------------------------------- WebSocket
    live.addEventListener('connection', ({ client }) => {
      const user = db.currentUser();
      if (!user) {
        client.close(4401, 'not_authenticated');
        return;
      }
      const hello: WsHello = { type: 'hello', protocol: 1, heartbeatSeconds: HEARTBEAT_SECONDS, at: new Date().toISOString() };
      client.send(JSON.stringify(hello));
      const ping = setInterval(() => {
        client.send(JSON.stringify({ type: 'ping', at: new Date().toISOString() }));
      }, HEARTBEAT_SECONDS * 1000);
      const unsubscribe = db.subscribe((change) => {
        // The session may have ended (sign-out) since the socket opened.
        if (db.currentUser()?.id !== user.id) return;
        const event = eventFor(user, change);
        if (event) client.send(JSON.stringify(event));
      });
      client.addEventListener('message', (event) => {
        let message: unknown;
        try {
          message = typeof event.data === 'string' ? JSON.parse(event.data) : null;
        } catch {
          message = null;
        }
        if ((message as { type?: unknown } | null)?.type !== 'pong') client.close(4400, 'invalid_message');
      });
      client.addEventListener('close', () => {
        clearInterval(ping);
        unsubscribe();
      });
    }),
  ];
}
