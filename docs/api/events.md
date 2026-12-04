# WebSocket `/ws`: live document events (contract v1)

The panel keeps one WebSocket open while the user is signed in. The server pushes a short
message whenever a document the user may see is created, changes status or leaves the
user's scope. Messages carry identifiers and codes only; the panel refetches the data it
shows through GraphQL. Message schemas are in `openapi.yaml` (`WsServerMessage`,
`WsClientMessage`); examples in `fixtures/events/`.

## Connection

`GET /ws` with the WebSocket upgrade, on the panel's own origin (nginx in `web` forwards
`/ws`). JSON text frames, UTF-8, camelCase keys.

The server checks, in this order:

1. **Origin.** The `Origin` header must equal one entry of `ALLOWED_ORIGINS` exactly
   (scheme, host and port). Missing or foreign: the handshake is refused with HTTP 403
   and no WebSocket is opened (the browser reports close code 1006). This stops other
   sites from opening a socket with the user's cookie.
2. **Session.** The `dm_session` cookie must hold a valid, unexpired JWT of an existing
   user. Otherwise the server accepts the handshake and closes at once with code
   **4401**, so the panel can tell "sign in again" from a network problem. Bearer tokens
   are not accepted on `/ws` in v1 (browsers cannot set headers on a WebSocket).

The first message after a successful handshake is always `hello`. Events and pings
follow. When the session's JWT expires while the socket is open, the server closes it
with 4401.

**The user can change while the socket is open.** The connection keeps the user it was
opened for, and the server re-loads that user from the database (by id, one primary-key
lookup) **before delivering each event and with every `ping`** (every 25 s), so a
changed scope never lets an event through and a quiet socket notices within 25 s:

- the user was deleted: close with **4401** (the panel shows the login screen, where the
  sign-in fails);
- the role or the department changed: close with **1000** and reason `user_changed`. The
  panel reconnects (with the normal backoff); the new connection uses the new scope and
  its `hello` refetches everything, the user (`me`) included.

The event that triggered the check is not delivered on the old connection.

## Server -> client

| `type` | Fields | When |
|---|---|---|
| `hello` | `protocol` (1), `heartbeatSeconds` (25), `at` | first message on every connection; the subscription is live from now on |
| `ping` | `at` | every `heartbeatSeconds` |
| `document.created` | `id`, `status` (`RECEIVED`), `department` (null), `at`, `version` (1), `assignmentVersion` (1) | a document was uploaded |
| `document.status_changed` | `id`, `status`, `department`, `at`, `version`, `assignmentVersion` | any status change: a stage advanced or failed, a person approved, rejected, retried or reclassified; also, with the status unchanged, an admin's retry of a stuck document and a change of the review assignment (below) |
| `document.removed` | `id`, `at`, `version`, `assignmentVersion` | the document left this user's scope (classified or reclassified into another department) |

```json
{"type": "document.status_changed", "id": "b8443dbf-8dfc-5252-ae74-b357d30d5f00",
 "status": "APPROVED", "department": "accounting", "at": "2026-11-23T09:41:07.172Z",
 "version": 5, "assignmentVersion": 2}
```

- `id`: the document id (UUID); `status`, `department`: the backend codes, as everywhere.
- `at`: when the change was committed (RFC 3339, UTC, milliseconds).
- `version`, `assignmentVersion`: the document's `version` and `assignmentVersion` after
  the change (the numbers GraphQL returns as `Document.version` and
  `Document.assignmentVersion`). Events are delivered at least once and, across API
  instances and reconnects, not strictly in order. Compare the pair: an event is newer
  when its `version` is greater than the cached one, or equal with a greater
  `assignmentVersion`; any other event is stale and changes nothing.
- A retry that only reschedules a stage (`stage_runs.outcome = retry`) is not a status
  change and sends no event; the stage history catches up on the next refetch.
- Exception: an admin's `retry` of a document stuck in a processing status keeps the
  status but bumps the version and `updatedAt`; it sends `document.status_changed` with
  the unchanged status, so open views drop the `retry` button.
- Exception: a change of the review assignment (`POST /assignment`: assignee or due
  date) keeps the status, `version` and `updatedAt` and bumps `assignmentVersion`; it
  sends `document.status_changed` with the unchanged status and version, so open lists
  and the detail refresh the assignee, the "assigned to me" filter and the available
  actions. A no-op assignment (the same assignee and due date) sends nothing.

**Who gets what.** An event goes to every connection whose user may see the document
after the change, by the same rule as `scope_documents`: admins see everything; a
reviewer sees documents of their department and documents they uploaded that have no
department yet. A user who could see the document before the change but not after gets
`document.removed` instead. Nobody learns about documents outside their scope.

## Client -> server

| `type` | Fields | When |
|---|---|---|
| `pong` | none | in answer to every `ping` |

Anything else (not JSON, an unknown `type`, a frame over 4 KiB) closes the socket with
4400.

## Heartbeat

- The server sends `ping` every `heartbeatSeconds` (25 s) and closes with **4408** when
  it has received nothing from the client for 60 s.
- The client answers each `ping` with `pong`. When it has received nothing (no event, no
  ping) for 60 s, it treats the socket as dead: it closes it (code 1000) and reconnects.

The underlying WebSocket ping frames of the server (uvicorn) are separate and invisible
to the page; the application-level ping exists because a page cannot see protocol pings.

## Close codes

| Code | Meaning | Client does |
|---|---|---|
| 1000 | normal close: from the client, it signed out or left; from the server (reason `user_changed`), the user's role or department changed | client side: nothing; from the server: reconnect with backoff (the next `hello` refetches everything) |
| 1001 | server shutting down or restarting | reconnect with backoff |
| 1006 | no close frame: network loss, or handshake refused (Origin) | reconnect with backoff |
| 1011 | unexpected server error | reconnect with backoff |
| 1012 | server restarting (sent by the ASGI server before the application shuts down; same meaning as 1001) | reconnect with backoff |
| 1013 | server cannot subscribe to events now (broker down), or the client fell behind: its send queue (256 events) overflowed or a send took over 10 s | reconnect with backoff (the next `hello` refetches everything) |
| 4400 | invalid client message | reconnect with backoff (a panel bug; log it) |
| 4401 | not signed in, the session expired, or the user was deleted | do not reconnect; clear the user and show the login screen |
| 4408 | heartbeat timeout | reconnect with backoff |

Backoff: 1 s, 2 s, 4 s, 8 s, 16 s, then 30 s, each with +-20 % jitter; reset after a
connection has stayed open for 30 s. While the browser reports `navigator.onLine ===
false`, wait for the `online` event instead. A 1006 on the very first attempt after a
successful login usually means the Origin is not in `ALLOWED_ORIGINS`: after 3 such
failures in a row the panel shows a quiet "live updates unavailable" notice (the data
is still correct, just not live).

## What the panel does with events

The panel uses TanStack Query; events only invalidate, they never patch cached data.

| Message | Action |
|---|---|
| `hello` (every one, the first included) | invalidate every document query (full refetch): changes made before the subscription was live (or while disconnected) were not announced. The session (`me`) only when the previous socket was closed with 1000 `user_changed` |
| `document.created` | invalidate the document lists (`documents`), `failedDocuments` and `stats` |
| `document.status_changed` | invalidate the lists, `failedDocuments` and `stats`; invalidate `document(id)` too unless the event is stale against the cached one (`version`, `assignmentVersion` as a pair, above; then only the detail is skipped: the lists may still be older than the detail). Invalidate `reviewHistory(id)` with the detail |
| `document.removed` | remove `document(id)` from the cache and invalidate the lists; an open detail view of it shows "no longer available to you" |

- Refetch after `hello`, not after `open`: the server is subscribed to the event stream
  only once `hello` is sent, so a refetch started then cannot miss a change. This holds
  for the first `hello` too: queries the panel ran before the socket was subscribed (the
  first page load) may already be out of date.
- Invalidations are batched (250 ms) so a burst (e.g. the seed uploading the examples)
  refetches each query once; `stats` at most once per 10 s.
- The inbox does not reorder or jump under the pointer: new rows are announced
  (`aria-live="polite"`, e.g. "1 new document") and appear on the next refetch of the
  first page; status changes of visible rows update in place and are announced politely
  without moving focus.

## Backend notes (stage 4)

- Each API instance binds its own exclusive, auto-delete queue to the `events` exchange
  with `document.#` and fans messages out to its sockets.
- The broker message (`messaging/messages.py` `DocumentEvent`, snake_case) gains
  `version` and `assignment_version` (required by this contract; an outbox row written
  before either existed is not forwarded), `previous_department` and `uploaded_by` (so the
  instance can decide `status_changed` vs `removed` per connection without a database
  query). The WebSocket message is the camelCase projection: `document_id` -> `id`; the
  internal fields are not sent.
- The per-connection check is the in-memory twin of `scope_documents`; both live in one
  module (`api/scope.py`) and are tested against each other.
- The upgrade handler checks the Origin before accepting and the cookie right after;
  the expiry of the JWT schedules the 4401 close.
- The user re-check ("Connection") runs before each delivered event and on each ping
  tick: a primary-key lookup of the user; deleted -> close 4401, role or department
  different from the connection's -> close 1000 (`user_changed`). The event is filtered
  with the re-loaded user, never with the stale one.
