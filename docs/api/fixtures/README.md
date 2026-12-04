# Contract fixtures

Realistic data for the panel's mocks and tests, in the exact shapes of contract v1.
Everything here passes `node docs/api/fixtures/check.mjs`; keep it that way.

## Files

| Path | Shape |
|---|---|
| `documents/*.json` | a GraphQL `Document` with every field selected (`__typename` on `DocumentData`) |
| `users/admin.json`, `users/reviewer-accounting.json` | `User`: GraphQL `me` and REST `GET /api/auth/me` / login response |
| `stats.json` | GraphQL `Stats` for 2026-10-25..2026-11-23 |
| `rest/*.request.json`, `rest/*.response.json` | REST bodies (schema per file in `check.mjs`, `restSchemas`) |
| `events/*.json` | WebSocket messages (`hello`, `ping`, `pong`, `document.*`) |
| `check.mjs` | the checker (below) |
| `generate.py` | regenerates everything above from the examples and the backend rules |

## Documents

Times are November 2026 (Europe/Warsaw). The first nine and the last two use the committed
examples (`datasets/examples/manifest.jsonl`): real file names, sizes, SHA-256 and expected
data; findings and field states come from the backend's validate-stage functions (for
invoices `pipeline/stages/validate.py`, for trainee requests and e-mails
`validate_records.py`).

| File | Status | Scenario |
|---|---|---|
| `01-ksef-0000-exported` | EXPORTED | KSeF XML, exempt (`zw`) lines; approved automatically and exported |
| `02-ksef-0001-approved` | APPROVED | KSeF XML approved automatically (export not run yet); uploaded by the accounting reviewer |
| `03-ksef-0002-extracted` | EXTRACTED | KSeF XML waiting for validation (`extracted` set, no findings yet); untouched for over an hour, so stuck: `retry` for the admin |
| `04-pdf-0000-needs-review-uncertain` | NEEDS_REVIEW | PDF, every rule passes, but fields are `uncertain` (no grounding before stage 3); only the NIPs `confirmed` (a bank account needs evidence in the text); no account finding: the seller's invoice 01, approved automatically, has the same account (trust on first use) |
| `05-pdf-0001-approved-corrected` | APPROVED | PDF; the model read the due date day/month swapped (`due_date` rule failed), the reviewer corrected it (`review.correctedFields`); the rules re-ran on the corrected data and all passed (`finalFindings`, `finalFieldStates` all `confirmed`) |
| `06-pdf-0002-needs-review-rule-failed` | NEEDS_REVIEW | PDF; gross total misread (`totals`/`gross_mismatch`, `totalGross` `rule_failed`) plus uncertain fields; the invoice number is found in the text layer (`confirmed`, basis `source_text` with offsets 8..17); a passed, informational `new_supplier_account` (no invoice of this seller approved yet) |
| `07-scan-0000-classified` | CLASSIFIED | scan classified by a model, extraction queued an hour ago and never ran: stuck, `retry` for the admin |
| `08-phone-0001-failed-classify` | FAILED | phone photo; the model server never answered: 3 retries (5 s, 30 s, 120 s), then failed; no department (admin only) |
| `09-scan-0002-failed-extract` | FAILED | scan; extraction timed out, then the model server went away; accounting |
| `10-ksef-correction-unsupported` | NEEDS_REVIEW | KSeF correction (`unsupported_variant`/`correction`), no extracted data: only `approve_with_corrections` |
| `11-email-received` | RECEIVED | e-mail just uploaded by the accounting reviewer; no department yet, visible to its uploader |
| `12-pdf-letter-text-ready` | TEXT_READY | 2-page PDF letter, text read, waiting for classification |
| `13-unknown-rejected` | REJECTED | file the fake model does not know (`fake_provider_unknown_file`), rejected by the admin (`not_for_organization` with a note) |
| `14-unknown-needs-review` | NEEDS_REVIEW | the same situation, waiting for a manual type choice (`reject`, `reclassify`) |
| `15-trainee-request-needs-review` | NEEDS_REVIEW | trainee request (PDF form); the trainee is enrolled in another course, so `trainee_registry`/`not_enrolled` fails at `courseCode` (`rule_failed`); name, number, date and justification found in the text, the request kind `model_judgement`; assigned to the admin with a due date of 20 Nov (overdue), `assignmentVersion` 2 |
| `16-customer-email-needs-review` | NEEDS_REVIEW | customer e-mail; the sender address has no domain, so `sender_address`/`invalid_address` fails at `sender`; the subject matches the header (`confirmed`), category, urgency and summary are `model_judgement` |

Fixtures are written from the **admin's** point of view at 2026-11-23T11:00:00Z (the
`hello` of `events/hello.json`): a document in a processing status whose `updatedAt` is
more than 15 minutes before that is stuck and offers the admin `retry` (03, 07). For a
reviewer, a mock:

- keeps the documents in scope: `department === user.department`, or
  `department === null && uploadedBy?.id === user.id`
  (for `users/reviewer-accounting.json`: 01-07, 09, 10, 11; 15 belongs to the trainee
  office, 16 to customer service);
- sets `stageRuns[].errorMessage` to `null` (admin-only);
- drops `retry` from documents in a processing status (only admins retry stuck documents);
  every other action is the same for both roles within scope.

A live mock computes `availableActions` itself (status, type, data, role and the current
time), so the fixture documents 03, 07, 11 and 12, which never move on in a mock, all
become stuck for the admin once their `updatedAt` is 15 minutes in the past.

Every document has `assignmentVersion` 1, or 2 with a saved assignment (15); a pending
review carries `reviewAssignment` with the admin's `assigneeOptions`.

Lists (`documents`, `failedDocuments`) are not stored: the mock filters, sorts and pages
`documents/*.json` and computes `totalCount` and `statusCounts`. The `rest/*.request.json`
files are valid requests against these documents (their `version` matches), and
`events/` follow them (`document.removed` is what the accounting reviewer gets when
`11-email-received` is classified as a customer e-mail). `rest/validate.*.json` are a
`POST /validate` of document 06 with the gross total fixed but the net total mistyped by
10 zl (two `totals` problems remain, and the passed `new_supplier_account` of a seller
without an approved invoice); `rest/too-many-requests.response.json` is a
rate-limited sign-in.

## Checking

```sh
node docs/api/fixtures/check.mjs              # libraries from frontend/node_modules
node docs/api/fixtures/check.mjs --deps DIR   # or from DIR/node_modules
```

Needs `graphql` (16), `yaml` (2), `ajv` (8) and `ajv-formats` (3). It checks that the
two contract files agree with each other (shared enums, `InvoiceInput` vs `Invoice`),
executes every GraphQL fixture against `schema.graphql` with a query selecting all
fields (enums, nullability, scalars, and no missing or extra keys), validates REST and
WebSocket fixtures against their OpenAPI schemas, validates every fixture invoice as a
REST `InvoiceInput`, and checks invariants a schema cannot express (failure iff FAILED,
review vs status, durations, field-state findings, summary, actions per status, final
findings only for approved data with one field state per leaf), and the grounding
evidence of every field state (contract 1.2): offsets only with `source_text`, `rule`
exactly with basis `rule` (a rule that passed for a `confirmed` leaf, one of its own
findings for a `rule_failed` one), `xml` only for KSeF XML, no basis for `uncertain` and
`model_judgement`, and none for a `confirmed` leaf of corrected data. GraphQL
`FieldStateEntry` and REST `RuleFieldState` must have the same fields and nullability.

## Regenerating

`generate.py` needs the backend package (stage 2 or later); see its docstring for the
`docker run` line. Output is deterministic (fixed ids, times and seeds). After a
contract change, update the generator, regenerate, run the checker and commit the
fixtures together with the contract change.
