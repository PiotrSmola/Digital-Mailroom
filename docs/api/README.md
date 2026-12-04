# API contract v1: backend <-> panel

This directory is the single source of truth for what the backend serves and the panel
uses. The panel is built against it with mocks; the backend implements it in stage 4
(stage 6 for exports and the other document types).

| File | What |
|---|---|
| `openapi.yaml` | REST (OpenAPI 3.1): auth, upload, files and previews, review actions, exports, health; error codes; WebSocket message schemas |
| `schema.graphql` | GraphQL: everything the panel reads |
| `events.md` | WebSocket `/ws`: handshake, messages, heartbeat, close codes, client behaviour |
| `fixtures/` | JSON fixtures for mocks and tests, a checker and their generator (`fixtures/README.md`) |

## Versioning rule

These files are the contract. **Any change to them is a contract change** and lands
together with the matching change on both sides (backend models and resolvers, panel
types, mocks and translations) and with regenerated fixtures that pass
`node docs/api/fixtures/check.mjs`. Additive changes (a new optional field, a new
endpoint) keep `v1` and bump the minor `info.version` in `openapi.yaml`; removing or
renaming anything, or changing a meaning, is a new major version. A new enum value
(status, finding code, error code) is additive for the server but needs a translation in
the panel, so it never ships on one side only.

## Which transport for what

| | Used for | Auth |
|---|---|---|
| REST `/api/...` | sign-in/out, upload, original files and page previews, every action that changes a document, exports, integrations | cookie (panel) or bearer (integrations) |
| GraphQL `POST /graphql` | every read of the panel: lists with counts, document details, failures, statistics | cookie or bearer |
| WebSocket `/ws` | "something changed" notifications | cookie only |
| `GET /health` | container healthchecks | none |

Everything is served on the panel's origin (`web`/nginx forwards `/api`, `/graphql`,
`/ws`, `/health`), so the panel uses relative URLs and there is no CORS.

Per view (plan, "Interfejs -> Widoki"):

| View | Reads (GraphQL) | Writes (REST) | Live (WS) |
|---|---|---|---|
| Login | (none) | `POST /api/auth/login`; app start: `GET /api/auth/me` | (none) |
| Inbox | `documents(filter, page, order)` with `totalCount`, `statusCounts` | `POST /api/documents` (button and drag-and-drop) | `document.*` invalidates the list |
| Details | `document(id)`; preview from `pages[].url` (PDF/image) or `file.url` fetched as text (raw XML, shown in a `<pre>`) | `approve`, `reject`, `reclassify`, `retry` as listed in `availableActions`; `validate` before approving with corrections | `status_changed`/`removed` for this id |
| Errors | `failedDocuments(page)` (`failure.stage`, `failure.errorCode`) | `retry`, `reject` | lists invalidated |
| Statistics | `stats(range)`: throughput, stage durations, failure and manual-review rates, mean time to decision (`meanTimeToDecisionMs`), all within the user's scope | (none) | throttled invalidation |
| Header | `me` | `POST /api/auth/logout` | (none) |

## Authentication

1. On start the panel calls `GET /api/auth/me`: `200` = signed in (keep the `User`),
   `401 not_authenticated` = show the login screen.
2. `POST /api/auth/login {email, password}` sets the `dm_session` cookie (JWT,
   `HttpOnly`, `SameSite=Strict`, `Path=/`, 8 hours; `Secure` behind HTTPS via
   `COOKIE_SECURE=true`) and returns the `User`. The panel never sees the token.
3. Every request sends the cookie automatically, including `<img src>` and `<iframe
   src>` for previews and the WebSocket handshake.
4. Any `401 not_authenticated` (REST, GraphQL) or WebSocket close 4401 means the
   session ended: clear the cached user and data, show the login screen, keep the
   current URL to return to.
5. `POST /api/auth/logout` clears the cookie (always 204); the panel closes its
   WebSocket (1000) and clears the query cache.

Integrations (and Swagger UI at `/docs`) get the same JWT as a bearer token from
`POST /api/auth/token` (OAuth2 password grant) and send `Authorization: Bearer ...`.

Cross-site protection: `SameSite=Strict` plus an `Origin` check. POST requests with an
`Origin` outside `ALLOWED_ORIGINS`, and cookie-authenticated POSTs without `Origin`,
get `403 origin_not_allowed`; the WebSocket refuses a foreign `Origin` at the handshake.
GraphQL accepts `POST` with `application/json` only (no `GET`), so it is covered too.

The server loads the user on every request (the JWT only carries the id), so deleting a
user or changing their role or department takes effect immediately. An open WebSocket
re-loads its user before delivering each event and with every `ping` (25 s) and closes
when the user changed: 4401 when the user was deleted, 1000 when the role or department
changed (the panel reconnects and refetches everything under the new scope; `events.md`,
"Connection").

Sign-in is rate-limited: after 5 failed attempts for one e-mail (or 20 from one address)
within 15 minutes, `POST /api/auth/login` and `/api/auth/token` answer
`429 too_many_requests` with `details.retryAfter` (seconds) and a `Retry-After` header.

## Roles and department scope

| Role | Sees | May act on |
|---|---|---|
| `admin` | every document | every document |
| `reviewer` (one `department`) | documents of their department, plus documents they uploaded that have no department yet (before classification, or type `unknown`) | the documents they see |

- One function, `scope_documents(query, user)`, applies this to REST, GraphQL and the
  WebSocket (whose in-memory twin uses the event's `department` and `uploaded_by`).
- A document outside the scope behaves exactly like a missing one: REST
  `404 document_not_found`, GraphQL `document(id)` = null, no events.
- Documents without a department that nobody uploaded (seed, integrations) are visible
  to admins only, e.g. an `unknown` document from the seed waits for an admin to pick its
  type. Uploads by a reviewer stay visible to them until classification routes them.
- Classification or reclassification into another department takes the document out
  of a reviewer's scope (`document.removed`).
- Role-only rules: exports are for `admin` and for reviewers of `accounting`
  (`403 forbidden` otherwise); `StageRun.errorMessage` (English technical text) is
  returned to admins only. Everything else is the same for both roles within scope.
- `availableActions` on each document is computed by the server from status, type, data
  and scope, so the panel shows exactly those buttons and repeats none of these rules:

| Status | Actions (when in scope) |
|---|---|
| `NEEDS_REVIEW`, type `unknown` | `reject`, `reclassify` |
| `NEEDS_REVIEW`, invoice with extracted data | `approve`, `approve_with_corrections`, `reject`, `reclassify` |
| `NEEDS_REVIEW`, invoice without data (unsupported KSeF variant, refused extraction) | `approve_with_corrections`, `reject`, `reclassify` |
| `NEEDS_REVIEW`, other known types (no data schema until stage 6) | `approve` (without data: `final` stays null), `reject`, `reclassify` |
| `FAILED`, invoice rejected with HTTP 422 during export | `approve_with_corrections`, `retry`, `reject` |
| `FAILED` | `retry`, `reject` |
| `RECEIVED`, `TEXT_READY`, `CLASSIFIED`, `EXTRACTED` with `updatedAt` more than 15 minutes ago ("stuck"), **admin only** | `retry` (queues the stage for the status again) |
| anything else | none |

**Assignments gate the actions.** While a review is pending (the first rows with
`NEEDS_REVIEW`, and the `FAILED` rows) and assigned to a reviewer, every other reviewer
gets no `approve`, `approve_with_corrections`, `reject`, `retry` or `reclassify`, and the
endpoints refuse them with `403 review_assigned_elsewhere`. The assignee and admins act
as the table says; an unassigned review is open to everyone in scope. An assignee who can
no longer see the document (role or department changed) does not count: the review is
then unassigned. `POST /validate` writes nothing and is not gated.

`document_data_required` applies to invoices only: approving another known type without
data is the normal case until stage 6. `retry` on a processing status that is not stuck
(or by a reviewer) is `409 document_not_stuck`; on any other status that is not FAILED
`409 document_not_retryable`.

## Review assignments

`POST /api/documents/{id}/assignment` saves the assignee and optional deadline for documents
awaiting review, including invoices whose export the receiver refused with HTTP 422.
An administrator can assign any user with access to the document. A reviewer can take an
unassigned review, change the due date of their own, or release it (`assigneeId: null`).
A reviewer cannot assign someone else (`422 invalid_review_assignee`), cannot touch a
review assigned to another user, and cannot set only a due date on an unassigned review
(`403 forbidden` for both).

The assignment has its own optimistic-concurrency counter, `Document.assignmentVersion`,
sent as `assignmentVersion` (`409 assignment_version_conflict` with
`details.assignmentVersion` when it moved on). A change bumps `assignmentVersion` only:
`version` and `updatedAt` stay, so assigning never conflicts with a decision another
person is sending. It is announced with `document.status_changed` carrying the unchanged
status (`events.md`). Sending the current assignee and due date again changes nothing:
no write, no event, no journal entry. Reclassifying into another department clears both
the assignee and the due date (and bumps `assignmentVersion`).

`Document.reviewAssignment` is set for a pending review and for the saved assignment of
a finished one. `reviewAssignment.pending` tells them apart: true exactly while the review
is pending (`NEEDS_REVIEW`, or `FAILED` with an export refused with HTTP 422), the same
condition as the `assignedToMe` filter and the action gate. A saved assignment
(`pending: false`) gates nothing and is never overdue; the inbox and the detail use the
same field.

The inbox can filter for reviews assigned to the caller (`assignedToMe`), overdue reviews
(`reviewOverdue`), or both. A review becomes overdue on the day after its deadline in
Europe/Warsaw. Finished documents remain visible in the general inbox.

## Review history and supplier accounts

`reviewHistory(documentId, beforeSequence)` lists successful human actions, newest first,
in pages of 20. Entries are numbered per document (`sequence` 1, 2, ...); pass a page's
`nextBeforeSequence` as `beforeSequence` for older entries. `version` is the document's
version after the action (an assignment leaves it unchanged). Each entry records the
actor, the action (`ReviewAction`) and the before/after values of the fields it changed,
as strings (`null` when absent; booleans `true`/`false`). The journal starts when this
feature is installed. It follows the document's current access scope.

`changes[].path` per action (camelCase, like every path at the API):

| `action` | Paths |
|---|---|
| `assign` | `assignee.id`, `assignee.displayName`, `dueOn` |
| `approve` | `status`, `invoice.<path>` for every invoice leaf that changed (`invoice.payment.dueDate`, `invoice.lines[0].netValue`; only for invoices) |
| `reject` | `status`, `reason` (a `RejectionReason`), `note` |
| `retry` | `status`, `stage` (the resumed stage) |
| `reclassify` | `status`, `docType`, `department`; `assignee.id`, `assignee.displayName` and `dueOn` when the move to another department cleared them |

The assignee is always two paths, its id and its display name at the time, so two users
with the same name stay distinguishable (`assignee.id` changes). Values of `status`,
`docType`, `department`, `reason` and `stage` are the backend codes.

For an invoice with a valid seller NIP, validation compares the seller and its account
with the earlier approved invoices (`APPROVED` or `EXPORTED`, automatically or by a
person: trust on first use; the first invoice of a seller establishes its accounts):

- the seller has approved invoices with accounts and this account is not among them:
  `bank_account_changed`, a failed finding that sends the invoice to review (a changed
  account is the classic invoice fraud). `params`: `account`, `known_accounts`
  (comma-separated);
- the seller has none yet: `new_supplier_account`, a passed, informational finding that
  does not block automatic approval. `params`: `account`;
- the account is on approved invoices of another NIP: `bank_account_other_seller`
  (failed, `payment.bankAccount`). `params`: `account`, `known_nips` (comma-separated);
- the seller's name is the name of approved invoices of another NIP:
  `seller_name_other_nip` (failed, `seller.nip`; a known supplier impersonated under a
  new NIP). Names are compared normalised: case, diacritics, punctuation, whitespace and
  the spellings of a Polish legal form ("Sp. z o.o." = "spółka z ograniczoną
  odpowiedzialnością"). `params`: `name`, `known_nips` (comma-separated);
- the account is one of the seller's: no account finding.

Known gap: the history is what was approved before the invoice was validated. Two first
invoices of a new seller with different accounts validated at the same moment both pass
with `new_supplier_account`; the next invoice with either account is then compared with
both.

Approving with corrections stores the same findings in `finalFindings` as
`POST /validate` shows.

## Naming and data conventions

- **camelCase at the API boundary**: GraphQL fields, REST JSON bodies, WebSocket
  messages, error `details`. The database and the broker stay snake_case; the API
  converts. Exceptions: the OAuth2 token response (`access_token`, `token_type`,
  `expires_in`) and `Finding.params` (below).
- **Field paths** (`Finding.field`, `FieldStateEntry.path`, `Review.correctedFields`,
  `details.errors[].path`) use the camelCase field names with 0-based indexes:
  `lines[0].netValue`, `payment.bankAccount`, `rateTotals[1].vat`. They address the
  `Invoice` exactly as GraphQL returns it and as `POST /approve` takes it, so the panel
  can map a path to its form field directly. (The backend stores `lines[0].net_value`;
  it converts each name segment snake -> camel.)
- **Codes, never text.** Enum values are the backend codes, identical in REST, GraphQL
  and WebSocket: statuses upper case (`NEEDS_REVIEW`), every other code lower
  snake_case (`invoice`, `accounting`, `rule_failed`, `gross_mismatch`,
  `llm_provider_unavailable`). The panel's i18n keys are these codes.
  VAT rates and payment forms are FA(3) codes (`"23"`, `"0 KR"`, `"zw"`; `"1"`..`"7"`)
  and therefore GraphQL scalars `VatRate`/`PaymentForm`, not enums.
- **Amounts** are decimal strings (`"1234.50"`), never JSON numbers; dates `YYYY-MM-DD`;
  instants RFC 3339 UTC with milliseconds (`2026-11-23T10:41:07.212Z`). Business dates
  (received day, reference date, export and stats ranges) are Europe/Warsaw days.
- **Versions.** Every document has `version`; it grows with every change of status,
  data or decision. REST actions take the version the user saw
  (`409 document_version_conflict` if it moved on). The review assignment has its own
  counter, `assignmentVersion` (above). WebSocket events carry both, so stale events
  can be ignored: compare (`version`, `assignmentVersion`) as a pair.
- **Data**: `extracted` is what extraction read; `final` what was approved (a copy of
  `extracted` for automatic approvals). `DocumentData` is a union (only `Invoice` in v1)
  so stage 6 can add trainee requests and e-mails without breaking queries.

## Findings and field states

`Document.findings` lists rule results and review reasons; `Document.fieldStates` one
state per extracted leaf field (`confirmed`, `uncertain`, `rule_failed`,
`model_judgement`) with the failed findings that point at it. The panel shows the state
next to each field and turns each finding into a sentence chosen by (`code`, `kind`) and
filled from `params`. A finding's `field` is a leaf (shown at that field), a container
(`lines`, `rateTotals`, `rateTotals[1]`: shown at that section or row) or null (shown
for the whole document). For every rule that held there is one finding with
`passed: true`, no kind, no field and empty params ("13 checks passed").

**Grounding evidence** (contract 1.2). Each `FieldStateEntry` also says what its state
rests on, from the `params` of the backend's field-state row (`basis`, `start`, `end`,
`rule`), typed:

| `state` | `basis` | `start`, `end` | `rule` |
|---|---|---|---|
| `confirmed` (KSeF XML) | `xml` | null | null |
| `confirmed` (found in the source text) | `source_text` | character offsets of the evidence in the source text (0-based, `end` exclusive), or null when not known | null |
| `confirmed` (vouched for by a passed rule, such as a NIP checksum or arithmetic tying a short value to grounded ones) | `rule` | null | that rule's code |
| `rule_failed` | `rule` | null | the code of one of its `findings` |
| `uncertain`, `model_judgement` | null | null | null |

In `finalFieldStates` and the `POST /validate` answer a person typed or checked every
value: `confirmed` leaves have no basis, `rule_failed` ones `rule` as above. The fields are
nullable and additive; a client that does not read them loses nothing.

`params` are passed verbatim from the backend: snake_case keys, string values (amounts
as decimal strings, dates `YYYY-MM-DD`, lists comma-separated). The panel formats them
with `Intl` before interpolating.

| `code` | `kind` | `field` | `params` | Stage |
|---|---|---|---|---|
| `line_positions` | `not_sequential` | `lines` | `positions` (comma-separated) | validate |
| `line_net_value` | `mismatch` | `lines[i].netValue` | `position`, `value`, `expected` | validate |
| `rate_totals` | `duplicate_rate` | `rateTotals[i]` | `rate` | validate |
| `rate_totals` | `unexpected_rate` | `rateTotals[i]` | `rate`, `net`, `vat` | validate |
| `rate_totals` | `net_mismatch` | `rateTotals[i].net` | `rate`, `value`, `expected` | validate |
| `rate_totals` | `vat_mismatch` | `rateTotals[i].vat` | `rate`, `value`, `expected` | validate |
| `rate_totals` | `missing_rate` | `rateTotals` | `rate`, `expected` | validate |
| `totals` | `net_mismatch` | `totalNet` | `value`, `expected` | validate |
| `totals` | `vat_mismatch` | `totalVat` | `value`, `expected` | validate |
| `totals` | `gross_mismatch` | `totalGross` | `value`, `expected` | validate |
| `due_date` | `before_issue_date` | `payment.dueDate` | `due_date`, `issue_date` | validate |
| `payment` | `paid_without_date` | `payment.paymentDate` | (none) | validate |
| `payment` | `date_without_paid` | `payment.paid` | `payment_date` | validate |
| `seller_nip` | `checksum` | `seller.nip` | `nip` | validate |
| `buyer_nip` | `checksum` | `buyer.nip` | `nip` | validate |
| `bank_account` | `missing` | `payment.bankAccount` | (none) | validate |
| `bank_account` | `checksum` | `payment.bankAccount` | `bank_account` | validate |
| `bank_account_changed` | (none) | `payment.bankAccount` | `account`, `known_accounts` (comma-separated) | validate |
| `new_supplier_account` (passed) | (none) | `payment.bankAccount` | `account` | validate |
| `bank_account_other_seller` | (none) | `payment.bankAccount` | `account`, `known_nips` (comma-separated) | validate |
| `seller_name_other_nip` | (none) | `seller.nip` | `name`, `known_nips` (comma-separated) | validate |
| `exemption_basis` | `missing` | `exemptionBasis` | (none) | validate |
| `exemption_basis` | `unexpected` | `exemptionBasis` | `exemption_basis` | validate |
| `buyer_organization` | `not_organization` | `buyer.nip` | `nip`, `expected` | validate |
| `seller_not_buyer` | `same_as_buyer`, `organization_seller` | `seller.nip` | `nip` | validate |
| `issue_date` | `after_reference_date` | `issueDate` | `issue_date`, `reference_date` | validate |
| `duplicate` | `already_received` | `number` | `number`, `seller_nip`, `document_ids` (comma-separated ids, link them) | validate |
| `trainee_number_format` | `invalid_format` | `traineeNumber` | `trainee_number` | validate |
| `request_kind` | `not_allowed` | `requestKind` | `request_kind`, `allowed` | validate |
| `trainee_registry` | `unknown_trainee` | `traineeNumber` | `trainee_number` | validate |
| `trainee_registry` | `name_mismatch` | `fullName` | `trainee_number`, `full_name`, `expected` | validate |
| `trainee_registry` | `unknown_course` | `courseCode` | `course_code` | validate |
| `trainee_registry` | `not_enrolled` | `courseCode` | `trainee_number`, `course_code`, `enrolled` | validate |
| `request_date` | `after_reference_date` | `requestDate` | `request_date`, `reference_date` | validate |
| `sender_address` | `invalid_address` | `sender` | `sender` | validate |
| `email_category` | `not_allowed` | `category` | `category`, `allowed` | validate |
| `email_urgency` | `not_allowed` | `urgency` | `urgency`, `allowed` | validate |
| `unknown_doc_type` | (none) | (none) | (none) | classify |
| `fake_provider_unknown_file` | (none) | (none) | (none) | classify or extract |
| `unsupported_variant` | one of the 25 `UnsupportedVariant` kinds (`correction`, `foreign_currency`, `settlement_adjustment`, `partial_payment`, ...) | (none) | `reason` (= kind), `element` (FA(3) path), `value` (optional) | extract |
| `no_extractor_for_type` | (none) | (none) | `doc_type` | extract or validate |
| `ksef_schema_invalid` | (none) | (none) | `count`, `problems` (English, newline-separated: technical detail) | extract |
| `invalid_extraction` | `ksef_xml` or `model` | (none) | `count`, `problems` (as above) | extract |
| `invalid_model_answer` | (none) | (none) | classify: none; extract: `count`, `problems` (as above; may be absent) | classify or extract |

`fake_provider_unknown_file` additionally gets the plan's hint on how to switch to a
real model. `invalid_model_answer`: the model kept answering something unusable (not JSON,
not one of the allowed values) after the correction requests; data that is JSON but does
not fit the invoice model is `invalid_extraction`/`model` instead. Codes, kinds and fields
come from `domain/rules/consistency.py`, `domain/rules/invoice.py`,
`domain/rules/trainee_request.py`, `domain/rules/customer_email.py`,
`pipeline/contracts.py`, `pipeline/stages/codes.py`, `llm/provider.py` and
`extraction/ksef/variants.py`; `tools/synth/README.md` ("Consistency problems") is the
backend's own table.

Stage errors (`StageRun.errorCode`, `DocumentFailure.errorCode`, GraphQL enum
`StageErrorCode`): `unexpected_error`, `stage_timeout`, `invalid_stage_result`,
`file_not_found`, `unsupported_file_type`, `corrupt_file` (also: no page images could be
made for the model), `llm_provider_not_configured`, `llm_provider_unavailable`,
`llm_request_rejected` (the model server refused the request, HTTP 4xx, e.g. a document
too long for its context; not retryable), `invalid_stage_input`.

**Final findings.** The pipeline's `findings` and `fieldStates` describe `extracted`.
When a person approves with `data`, the server re-runs the validate-stage rules on
`final` and stores the result separately, as `Document.finalFindings` and
`finalFieldStates` (same types; paths address `final`; every rule's row from stage
`validate`; a leaf is `rule_failed` when a failed finding points at it, otherwise
`confirmed`). Both stay empty when `final` is a copy of `extracted`. In the database this
is one findings table with a `target` column (`extracted` | `final`); the API exposes the
two targets as separate fields, so a query never mixes them and the existing
`findings` keep their meaning.

## Error codes

Every REST error body is `{"code": "<ErrorCode>", "details"?: {...}}` (only
`duplicate_document` adds a top-level `id`, as implemented in stage 2). GraphQL errors
carry the same codes in `extensions.code` (and `extensions.details`); a request without
a session gets HTTP 401 `{"code": "not_authenticated"}` before GraphQL runs.

| Code | HTTP | Where | Meaning, `details` |
|---|---|---|---|
| `not_authenticated` | 401 | everywhere except login, token, logout, health | no or invalid session/token |
| `invalid_credentials` | 401 | login, token | wrong e-mail or password (never says which) |
| `too_many_requests` | 429 | login, token | too many failed attempts; `retryAfter` (seconds; also the `Retry-After` header) |
| `forbidden` | 403 | exports, assignment | action outside the caller's role or assignment |
| `review_assigned_elsewhere` | 403 | approve, reject, retry, reclassify | the pending review is assigned to another reviewer |
| `origin_not_allowed` | 403 | every POST | cross-site request |
| `not_found` | 404 | unknown route | |
| `method_not_allowed` | 405 | known route, wrong method | |
| `invalid_request` | 422 / GraphQL | any body, parameter or GraphQL argument (e.g. `first` > 100) | `errors[]` = `{path, type}` |
| `internal_error` | 500 | anywhere | logged with a correlation id |
| `missing_file` | 400 | upload | no `file` part or no file chosen |
| `empty_file` | 400 | upload | |
| `invalid_upload` | 400 | upload | not multipart, malformed, truncated, two files |
| `file_too_large` | 413 | upload | over `MAX_UPLOAD_BYTES` (10 MiB) |
| `unsupported_file_type` | 415 | upload | not PDF, JPEG, PNG, XML or .eml |
| `duplicate_document` | 409 | upload | same bytes as document `id` |
| `document_not_found` | 404 | `/api/documents/{id}/...` | missing, malformed id, or outside scope |
| `page_not_found` | 404 | page preview | no such page |
| `document_version_conflict` | 409 | actions | `status`, `version` now |
| `document_not_reviewable` | 409 | approve, validate, assignment | action unavailable for the current `status` (an assignment needs a pending review) |
| `document_not_rejectable` | 409 | reject | not NEEDS_REVIEW or FAILED; `status` |
| `document_not_retryable` | 409 | retry | neither FAILED nor a processing status; `status` |
| `document_not_stuck` | 409 | retry | a processing status, but `updatedAt` is less than 15 minutes old or the caller is not an admin; `status` |
| `document_not_reclassifiable` | 409 | reclassify | not NEEDS_REVIEW; `status` |
| `document_type_required` | 409 | approve, validate | type `unknown`: reclassify first |
| `invalid_document_data` | 422 | approve, validate | `errors[]` with paths relative to `data` |
| `document_data_required` | 422 | approve | an invoice without `data` and with nothing extracted (other types are approved without data) |
| `document_data_not_supported` | 422 | approve, validate | `data` for a type without a schema in v1 |
| `note_required` | 422 | reject | reason `other` without a note |
| `invalid_review_assignee` | 422 | assignment | the selected user is unavailable for this review, or a reviewer chose someone else |
| `assignment_version_conflict` | 409 | assignment | `assignmentVersion` now |
| `invalid_cursor` | GraphQL | `page.after` | cursor not from this query |
| `invalid_date_range` | 422 / GraphQL | exports, `stats` | `from` after `to`, or over 366 days |

`details.errors[].type` is the Pydantic error type (`missing`, `string_pattern_mismatch`,
`greater_than`, `extra_forbidden`, ...). The panel translates the common ones next to
the field and falls back to a generic sentence; its own Zod validation catches most of
them before sending.

The panel's translation test reads every code family from these files: `ErrorCode`
(`openapi.yaml`) and the enums of `schema.graphql` (`DocumentStatus`, `Stage`,
`StageOutcome`, `DocType`, `Department`, `ContentKind`, `FieldState`, `UserRole`,
`FindingCode`, `FindingKind`, `StageErrorCode`, `RejectionReason`, `DocumentAction`,
`ReviewAction`),
and fails when `pl` or `en` lacks one.

## Approving with corrections: why the whole invoice

`POST /api/documents/{id}/approve` takes the complete corrected invoice in `data`
(`InvoiceInput`, the camelCase `Invoice`), not a JSON Patch of changed fields:

- the server validates the whole invoice with the same model as extraction, so the
  approved data is a valid `Invoice` by construction; a patch would need merge rules
  and still a full validation afterwards;
- adding or removing invoice lines shifts indexes, which makes patches fragile;
  replacing the whole object is idempotent and has no ordering problems;
- the form (React Hook Form) already holds the whole invoice, initialised from
  `final ?? extracted`, and the same shape covers typing in data that extraction could
  not read (an unsupported KSeF variant);
- the server computes what changed (`Review.correctedFields`) from `extracted` and
  `final`, so the audit trail does not depend on the client.

Before the confirmation the panel sends the same invoice to
`POST /api/documents/{id}/validate`, which answers the findings and field states the rules
give for it without saving anything; the confirmation dialog lists the changed fields and
what still fails. Approving then stores exactly that result as `finalFindings` /
`finalFieldStates` (the server re-runs the rules on `final`; it does not trust a copy from
the client). Remaining failed findings do not block the approval: a person may approve
what a rule flags (a seller's arithmetic error is still the invoice as issued).

The payload is a few kilobytes. `fixtures/check.mjs` verifies that every invoice the
fixtures return through GraphQL validates as `InvoiceInput`, so the panel can send back
what it shows.

## What exists and what comes later

| Piece | Status |
|---|---|
| `POST /api/documents` (multipart, 202/400/409/413/415) | implemented (stage 2), without auth |
| `GET /health` | implemented (stage 0) |
| Statuses, stages, codes, findings, field states, stage runs, `version` | implemented in the pipeline (stage 2); the API exposes them in stage 4 |
| `pipeline/actions.retry_document`, `reclassify_document` | implemented (stage 2); endpoints in stage 4 |
| Auth (login, token, logout, me, cookie, Origin check), `scope_documents` | stage 4 |
| File and page preview endpoints, approve, validate, reject | stage 4 |
| GraphQL (Strawberry, DataLoader) | stage 4 |
| WebSocket `/ws` | stage 4 |
| Exports CSV/XML, other document types' data, `export` stage | stage 6 |
| `stats` | schema now; implementation with the Statistics view (stage 6 in the plan) |

Backend changes this contract asks of stage 4 (beyond implementing the endpoints):

- `documents.uploaded_by` (nullable FK to `users`, set by intake from the caller; the
  seed leaves it null) for the reviewer scope rule.
- `documents.page_count` (set by the text stage for PDFs and images) for
  `Document.pages`.
- `FAILED -> REJECTED` in `TRANSITIONS` (`domain/status.py`), for rejecting a corrupt
  file.
- `DocumentEvent` gains `version`, `previous_department` and `uploaded_by`
  (`events.md`, "Backend notes").
- GraphQL enums are generated from the backend `StrEnum`s by value (Strawberry uses
  member names by default, which would give `INVOICE` instead of `invoice`).
- A JSON error handler for FastAPI's 404/405/422 and unexpected exceptions, so every
  error has the `{code, details?}` shape.
- An API-layer converter for field paths and data keys (snake_case <-> camelCase).
- `POST /validate` and the rule re-run on approval with `data`: `findings.target`
  (`extracted` | `final`, default `extracted`), so the two sets of findings and field
  states live side by side; GraphQL reads them as `findings`/`fieldStates` and
  `finalFindings`/`finalFieldStates`.
- `retry` for stuck documents (admin, processing status, `updated_at` older than 15
  minutes): queue the status's stage again with a new correlation id, bump the version and
  emit `document.status_changed`.
- Sign-in rate limiting (per e-mail and per client address, 15-minute window) with
  `429 too_many_requests`.
- The WebSocket re-check of the user (`events.md`, "Connection").
- **A registry per code family.** Every code the backend can write or send lives in one
  registry per family (finding codes, finding kinds, stage error codes, REST error codes),
  collected from the modules that define them (`pipeline/contracts.py`,
  `pipeline/stages/codes.py`, `llm/provider.py`, `domain/rules/*`,
  `extraction/ksef/variants.py`, the API's error codes), and a backend test asserts that
  each registry equals the matching enum of `schema.graphql` (`FindingCode`,
  `FindingKind`, `StageErrorCode`) or `ErrorCode` in `openapi.yaml`. A new code then
  fails the backend gate until the contract (and with it the panel's translations) has
  it. Contract 1.0 missed `invalid_model_answer`, `llm_request_rejected`,
  `settlement_adjustment` and `partial_payment` for lack of exactly this test.

## Decisions (where the plan left a choice)

1. camelCase at the API boundary, including field paths; `params` verbatim.
2. GraphQL enum values = backend codes (lower case except statuses); FA(3) codes as
   scalars.
3. Approve takes the whole corrected invoice (above). With `data` the server re-runs the
   rules on `final` and stores them apart from the pipeline's findings (`finalFindings`,
   `finalFieldStates`); `POST /validate` gives the same result beforehand without saving.
   Remaining failed findings never block an approval.
4. Optimistic concurrency with `version` on every action (optional for integrations).
5. Reviewer scope includes their own uploads without a department; department-less
   documents from the seed are admin-only.
6. Reject also from FAILED; reasons are codes (`RejectionReason`), `other` needs a note.
7. Bearer tokens via an OAuth2 password-grant `POST /api/auth/token` (also enables
   "Authorize" in `/docs`); the WebSocket is cookie-only.
8. CSRF: `SameSite=Strict` plus an `Origin` allow-list on every POST and on `/ws`.
9. `document.removed` event when a document leaves a user's scope.
10. Cursor pagination forwards only (`first` <= 100); `statusCounts` ignore the status
    part of the filter and list every status.
11. Exports select by received day (Europe/Warsaw), the day that matters for the VAT
    deduction; CSV is RFC 4180 with dot decimals and formula-injection guarding.
12. Files are served with `nosniff`; PDFs, images and page PNGs inline, XML and e-mails
    always as attachments (the panel fetches XML as text and shows it in a `<pre>`).
    Caching is `private, no-cache` with the SHA-256 as ETag (revalidated, so access is
    checked on every use); XML also gets a CSP sandbox.
13. Identical bytes are a `409 duplicate_document` for good, also after the first upload
    was rejected.
14. Admins may `retry` a document stuck in a processing status for more than 15 minutes.
15. Sign-in is rate-limited (`429 too_many_requests` with `retryAfter`).
16. An open WebSocket follows changes of its user: it re-loads the user before each event
    and with each ping and closes (4401 deleted, 1000 role or department changed).

## Using the contract in the panel

- Types: `graphql-codegen` from `docs/api/schema.graphql` (scalars: `DateTime`, `Date`,
  `Decimal` -> `string`; `JSON` -> `Record<string, string>`; `VatRate` ->
  `'23' | '8' | '5' | '0 KR' | 'zw'`; `PaymentForm` -> `'1' | ... | '7'`), and
  `openapi-typescript` from `docs/api/openapi.yaml` for REST bodies and `ErrorCode`.
- Mocks: MSW handlers. For `/graphql`, execute the request against `schema.graphql`
  with `graphql-js` and resolvers backed by `fixtures/` (filter, sort and page the
  documents, compute `statusCounts`, apply the reviewer scope), so every panel query is
  validated against the real schema in tests. REST handlers return the `fixtures/rest`
  bodies and mutate the in-memory documents; a fake socket replays `fixtures/events`.
- Tests: run `node docs/api/fixtures/check.mjs` in the panel's check (it resolves its
  libraries from `frontend/node_modules` by default, `--deps <dir>` otherwise); the panel
  needs `graphql`, `yaml`, `ajv` and `ajv-formats` as dev dependencies, and the
  `web-tests` service needs `./docs/api` mounted read-only (it builds from `./frontend`
  only today).
