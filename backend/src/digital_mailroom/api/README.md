# API layer: conventions

The contract is `docs/api/` (`README.md`, `openapi.yaml`, `schema.graphql`, `events.md`).
Implement exactly what it says. This file covers how the backend code is organised to do
that. Everything below exists already; reuse it, don't re-implement it.

## Modules

| Module | What it gives you |
|---|---|
| `deps.py` | `CurrentUserDep`, `AdminDep`, `SessionDep`, `SettingsDep` (and the functions `current_user`, `require_admin`, `db_session`, `get_app_settings`) |
| `auth.py` | `CurrentUser`, `AUTH_COOKIE_NAME`, `issue_token`, `decode_token`, `load_user`, `user_from_token`, password checks, cookie set/clear |
| `scope.py` | `scope_documents(stmt, user)`, `document_scope_clause(user)`, `can_see(document, user)`, `can_see_values(department, uploaded_by, user)` |
| `errors.py` | `ErrorCode` (the only registry of REST error codes), `ApiError`, `error_response`, `error_body`, `field_errors`, `install_error_handlers` |
| `schemas.py` | `CamelModel`, `to_camel`, `camel_path`, `camel_keys` |
| `origin.py` | `origin_allowed(origin, settings)`, `OriginCheckMiddleware` (installed in `app.py`) |
| `files.py` | `file_response(...)`, `file_headers(...)`, `disposition_for(...)`, `etag_matches(...)`, `not_modified(...)` |
| `ratelimit.py` | sign-in rate limit (used by `rest/auth.py` only) |
| `rest/` | REST routers, all included into `api_router` (prefix `/api`) |

## Authentication

- Protect a route with a `user: CurrentUserDep` parameter (or `AdminDep`). It accepts
  the `dm_session` cookie or `Authorization: Bearer <jwt>`; the bearer token wins when
  both are sent. Failure is `401 {"code": "not_authenticated"}`.
- The JWT carries only the user id. `current_user` loads the user from the database on
  every request, so `CurrentUser.role` and `.department` are always current. Never put
  role or department into a token, and never cache a `CurrentUser` across requests.
- `current_user` shares the request's `SessionDep` and ends its own read transaction,
  so the route receives the session with **no transaction in progress**.
- `CurrentUser.role` is `db.models.UserRole` (a `StrEnum`: `== "admin"` works);
  `.department` is the plain code (`"accounting"`) or None for admins. Use `.is_admin`.
- WebSocket: read the cookie yourself (`websocket.cookies.get(AUTH_COOKIE_NAME)`), call
  `decode_token(token, settings)` (no DB; gives `expires_at` for the 4401 timer) and
  `load_user(session, claims.user_id)` for the initial load and for each re-check. No
  bearer on `/ws`.

## Scope

- Every query over `documents` that serves a user goes through
  `scope_documents(select(...), user)`, including counts, lists, the detail and the row
  an action locks. A document outside the scope is answered exactly like a missing one
  (`404 document_not_found`, GraphQL `null`). Don't check the scope after loading and
  answer 403.
- The rule: an admin sees everything; a reviewer sees their department, plus their own
  uploads that have no department yet. Department-less documents of the seed and of
  integrations are admin-only.
- The WebSocket filters events with `can_see_values(event.department,
  event.uploaded_by, user)` (and with `event.previous_department` for "could see
  before", to pick `document.removed`). Tests assert that `scope_documents` and
  `can_see_values` agree; if you change one, change the other.

## Errors

- Raise `ApiError(status, ErrorCode.X, **details)` from routes and dependencies. Detail
  keys are written snake_case in Python and come out camelCase:
  `ApiError(409, ErrorCode.DOCUMENT_VERSION_CONFLICT, status=doc.status,
  version=doc.version)` gives `{"code": "document_version_conflict", "details":
  {"status": "NEEDS_REVIEW", "version": 4}}`. Enums go by value, UUIDs as strings.
  Use `headers=` for response headers and `extra=` only for `duplicate_document`'s
  top-level `id`.
- Never return free text: codes only. A new code goes into `ErrorCode` **and**
  `openapi.yaml` `ErrorCode` in the same change (a test compares them).
- FastAPI's own errors already have the contract's shape: unknown route
  `404 not_found`, wrong method `405 method_not_allowed`, schema mismatch
  `422 invalid_request` with `details.errors = [{path, type}]` (camelCase paths with
  `[i]` indexes, the location prefix `body`/`query`/`path` dropped), unexpected
  exception `500 internal_error` (logged with a correlation id, also sent as
  `X-Correlation-Id`). For `invalid_document_data` (paths relative to `data`), build
  the list with `field_errors(exc.errors())` from the Pydantic `ValidationError`.
- A malformed document id is `404 document_not_found`, not 422. Take the id as `str`
  and parse it yourself.

## Naming at the boundary

- REST request and response models derive from `CamelModel`: snake_case attributes,
  camelCase JSON. Request models forbid unknown members (`extra="forbid"`, the
  contract's `additionalProperties: false`).
- Stored paths and data are snake_case. Convert them on the way out with `camel_path`
  (`lines[0].net_value` -> `lines[0].netValue`) and `camel_keys` (document data). Leave
  `Finding.params` as stored (verbatim, by contract).
- The OAuth2 token response is the one snake_case body (`rest/auth.py`).

## Cross-site protection

- `OriginCheckMiddleware` refuses every POST/PUT/PATCH/DELETE whose `Origin` is not in
  `ALLOWED_ORIGINS`, and any such request that carries the session cookie without an
  `Origin`, with `403 origin_not_allowed`. It runs before routing, so routes need
  nothing. Requests with `Authorization: Bearer` and no `Origin` pass.
- `/ws` must call `origin_allowed(websocket.headers.get("origin"), settings)` before
  `accept()`, and refuse with HTTP 403 (`await websocket.close(code=1008)` before accept
  makes Starlette answer 403).
- GraphQL must accept `POST` with `application/json` only. No `GET`, no form posts.
- Tests: send `Origin: http://localhost:8080` (in the test settings' defaults) with
  cookie requests, or use bearer headers.

## Files

`GET /api/documents/{id}/file` and `/pages/{n}.png` use `files.file_response(request,
path, content_type=..., filename=..., etag=sha256 or f"{sha256}-{n}", download=...)`.
Page previews pass `disposition="inline"`. XML and e-mails are always attachments with
`nosniff` (XML also gets a CSP sandbox), `Cache-Control: private, no-cache`, a quoted
ETag, and `304` on `If-None-Match`.

## Database changes of stage 4 (migration 0003)

- `documents.uploaded_by` (set by `intake.ingest(uploaded_by=...)`; the upload route
  passes the user), `documents.page_count` (the text stage sets it for PDFs and images).
- `validation_results.target` (`domain.document.FindingTarget`: `extracted` | `final`).
  The pipeline replaces only `extracted` rows. Approval with data writes `final` rows.
- `FAILED -> REJECTED` is in `domain/status.py` `TRANSITIONS`.
- `documents.version` already existed; every guarded update bumps it.
- `login_failures` (rate limit).
- 0003 is idempotent: a database migrated along the earlier linear history (0002 ->
  0003 -> 0003_trainees -> 0004) is stamped `0004` and runs 0003 again on its way to
  the merge 0005 (`tests/integration/test_migrations.py`).

## Review assignments and journal (migration 0009)

- `documents.assignment_version`: the assignment's own counter (`review.actions.assign_review`);
  an assignment keeps `version` and `updated_at`.
- `review_changes` is keyed by `(document_id, sequence)`; `version` (the document's
  version after the action) can repeat, because assignments keep it.
- Downgrading to 0008 is lossy: its key `(document_id, version)` holds one entry per
  version. Entries that share a version are merged into the decision of that version
  (or the newest entry); it keeps its actor, action and time and gets every merged
  entry's `changes` in journal order. Changes survive, the separate assignment entries
  (their actors and times) do not. The assignee keeps its new paths (`assignee.id`,
  `assignee.display_name`); the old "Name (id)" text is not rebuilt.

## Tests

- Unit tests need no services. Integration tests use the `migrated_database` fixture (a
  scratch database at `head`) and an app from `create_app(settings)` inside its lifespan.
- Fixtures in `tests/conftest.py`: `make_user` (`await make_user(role=UserRole.REVIEWER,
  department=Department.ACCOUNTING)`, a `CurrentUser` in the scratch database, password
  `TEST_PASSWORD`) and `admin_headers` (bearer headers of a new admin). For another
  user's bearer: `{"Authorization": f"Bearer {issue_token(user.id, settings)}"}`.
