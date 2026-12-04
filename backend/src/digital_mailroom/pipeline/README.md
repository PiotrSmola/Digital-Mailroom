# Pipeline contracts (stages 2 and 3)

How intake, the stage runner and the stage handlers fit together. The shared pieces are
code, not prose: read them first.

| Piece | Module |
|---|---|
| Statuses, stages, allowed transitions, `next_stage`, `can_transition` | `domain/status.py` |
| Content kinds, document types, field states | `domain/document.py` |
| Tables `documents`, `stage_runs`, `validation_results`, `outbox` | `db/models.py`, migration `0002` |
| Table `exports` (webhook deliveries), queueing `export`, recording attempts | `db/models.py`, migration `0004`, `export/schedule.py` |
| `StageMessage`, `DocumentEvent` (JSON bodies) | `messaging/messages.py` |
| Exchanges, queues, retry delays, `retry_exchange_for` | `messaging/topology.py` |
| Writing messages: `enqueue`, `enqueue_stage`, `enqueue_event` | `messaging/outbox.py` |
| Consumer/publisher setup that survives a dropped link: `BrokerConnection.run_setup` | `messaging/connection.py` |
| Handler types, storage paths, reference date, shared codes | `pipeline/contracts.py` |

Everything is English; codes are snake_case and at most 64 characters.

## Ownership

| Part | Owner | Files (new unless noted) |
|---|---|---|
| A: outbox relay, stage runner, worker processes | agent A | `messaging/relay.py`, `pipeline/runner.py`, `pipeline/worker.py`, `pipeline/actions.py` (manual retry), Compose services `worker-io`, `worker-llm`, `relay` |
| B: intake and sample uploads | agent B | `intake/service.py`, `api/rest/documents.py` (`POST /api/documents`), `tools/seed.py` (edit), the seed's datasets volume in Compose |
| C: stage logic | agent C | `pipeline/stages/{__init__,text,classify,extract,validate}.py`, `llm/fake.py`, KSeF extractor in `extraction/ksef/`, invoice rules in `domain/rules/` |

A and C meet only at `pipeline/contracts.py` and `pipeline.stages.build_handlers`; A
tests with stub handlers, C tests handlers without a database or broker.

## Stage handlers (C implements, A calls)

```python
# digital_mailroom/pipeline/stages/__init__.py  (owned by C)
def build_handlers(settings: Settings) -> Mapping[Stage, StageHandler]: ...


# one per stage
async def handle(ctx: StageContext, document: DocumentSnapshot) -> StageResult: ...
```

`StageResult = Advance | Retry | Fail` (`pipeline/contracts.py`):

- `Advance(status, updates=DocumentUpdates(...), findings=(...), model=None)`: success.
  `status` must be in `STAGE_SUCCESS[stage]` (e.g. validate: `APPROVED` or
  `NEEDS_REVIEW`). `updates` names the columns to set (`None` = unchanged):
  `content_kind`, `doc_type`, `department`, `source_text`, `extracted`, `final`.
  `findings` replace the `validation_results` rows of this stage and of every later
  stage (a re-run makes them stale).
- `Retry(error_code, message)`: a transient problem (timeout, model not reachable).
- `Fail(error_code, message)`: permanent (corrupt or unsupported file); no retry.

The result types validate themselves in `__post_init__`: codes (`code`, `kind`,
`error_code`) are snake_case, at most 64 characters; `params`, `extracted` and `final`
hold only JSON values (`check_json`: Decimals and dates already strings, finite floats,
string keys); no text contains NUL (`\x00`) or a lone surrogate (not valid UTF-8, the
driver cannot encode it). A violation raises `ValueError` in the handler, i.e. retried
and then FAILED, never an endless loop. Exception: `DocumentUpdates.source_text` may
contain NUL; the runner strips it.

Handlers:

- never open a database session, never publish, never sleep for retries;
- read the file with `document.file_path(ctx.data_dir)`, never with a path of their own;
- use `ctx.lookups` for the read-only queries they need (the invoice duplicate check);
- may raise: the runner treats any exception as `Retry(UNEXPECTED_ERROR, repr(exc))`;
- run blocking or CPU-heavy work via `asyncio.to_thread`: handlers share the worker's
  event loop. Native code that may hang, crash or is not thread-safe (pdfium text and
  page rendering, image decoding, Tesseract OCR) runs in a child process instead,
  `pipeline.isolation.run_isolated(fn, *args, time_limit=...)`, which kills the child on
  its time limit or when the handler is cancelled (a thread cannot be stopped, and a
  lock it held would block every later call). The children fork from a server that has
  already imported `PRELOAD_MODULES` (pdfium, `extraction.ocr`, `llm.images`,
  `stages.text`) and the worker's main module, so a call starts in tens of milliseconds
  (without the main module each child imported the whole worker again: about 1.3 s). A
  function run this way must live in a module the fork server imports, or every call
  pays for importing its module;
- finish within the stage timeout (settings `STAGE_TIMEOUT_<STAGE>`, read by
  `runner.configured_stage_timeouts`: text 120 s, classify 300 s, extract 600 s,
  validate 60 s, export 120 s), or the runner cancels them and records
  `Retry(STAGE_TIMEOUT)`. A worker's Docker `stop_grace_period` exceeds the longest
  timeout of its stages (worker-llm: 630 s for extract's 600 s);
- do not emit events: the runner emits `document.status_changed` for every status change;
- record a `model` name (`fake`, the LM Studio model id) when they called a model.

What each stage sets:

| Stage | Input | Success | Sets |
|---|---|---|---|
| text | RECEIVED | TEXT_READY | `content_kind` (from the `content_type` intake stored; bytes that contradict it are `corrupt_file`), `source_text` (by file, see the next table) |
| classify | TEXT_READY | CLASSIFIED, or NEEDS_REVIEW for `unknown` (`unknown_doc_type`, `invalid_model_answer`, `fake_provider_unknown_file`) | `doc_type`, `department` (invoice -> `accounting`); KSeF XML and `.eml` without a model, everything else by the model |
| extract | CLASSIFIED | EXTRACTED, or NEEDS_REVIEW (`unsupported_variant`, `ksef_schema_invalid`, `invalid_extraction`, `invalid_model_answer`, `fake_provider_unknown_file`, `no_extractor_for_type`) | `extracted` (JSON of `Invoice`, amounts as strings); KSeF XML by `parse_fa3`, everything else by the model |
| validate | EXTRACTED | APPROVED (all rules passed, no `uncertain` field) or NEEDS_REVIEW | `final` = `extracted` when APPROVED; findings with field states |
| export | APPROVED | EXPORTED | nothing on the document; the attempt goes to `exports` (types with an exporter only, `export.has_exporter`: invoices) |

The text stage by file (`pipeline/stages/text.py`):

| File (stored `content_type`) | `content_kind` | `source_text` |
|---|---|---|
| PDF whose pages all show their text (no page flagged, see below) with at least `MIN_PDF_TEXT_CHARS` = 50 visible printable characters | `text` | the visible text layer of every page (pdfium) |
| PDF with a page flagged for OCR, or with fewer visible characters (a scan) | `image` | page by page, the page's visible layer text, then its OCR text: of the flagged pages, or with no page flagged of the first pages (at most `OCR_MAX_PDF_PAGES`); with any layer text, each part after a marker line such as `[page 2: OCR]` |
| JPEG, PNG | `image` | the OCR text (Tesseract, `OCR_LANGUAGE`); none when Tesseract reads nothing |
| `.eml` | `email` | the main headers and the plain-text body |
| KSeF XML (`Faktura` root) | `xml` | none: the extractor reads the XML |

Hidden text (`extraction/pdf_layer.py`): a PDF's text layer may hold text a reader never
sees, which would otherwise confirm values nobody can check on the page. Each page is
rendered at 72 dpi twice, as it is and with all its text switched to render mode 3. A
character is kept only when:

- it is legible by its size: its font size scaled by its matrix at least 3.5 pt across
  the baseline and 3 pt along it, and a letter's or digit's glyph box at least 1.5 px
  (a 4 pt footer stays; 1-3 pt text, text squashed to a hairline or by `Tz`, and tiny
  glyphs go);
- it holds ink of its own: the renders differ in its box (and the one-pixel ring
  around it) on at least 30 % of the box's area, not counting the ink of the characters
  of different text near it (every pixel near a rule character or a character on
  another line, and the pixels wholly inside a same-line neighbour's box). So text in
  render mode 3 or 7, white or transparent, clipped, covered by an image or rectangle
  (also down to a thin strip), in an optional-content layer that is off, outside the
  page box, laid on a dot leader, `----` or `____`, or placed just above or below a
  visible line, is dropped; text typed on a form line keeps its own strokes.

A page is flagged for OCR when:

- it holds content ink (a scan) and either fewer than 50 visible characters or more
  invisible characters than visible ones (a searchable scan: its invisible layer is
  dropped);
- it has no text layer but content ink;
- characters of different text overlap (by 30 % of the smaller box; every box is
  compared with every box it touches, a large glyph's included), neither of them a rule
  character (underscores, hyphens, dashes, dots, ellipses: those are judged by the ink
  rule above): invisible text laid over visible text changes the same pixels, so its
  text layer is dropped altogether.

Known limits: the checks trust the font's account of its glyphs. A font whose ToUnicode
map or glyph boxes lie (a glyph drawn as "1" but mapped to "7") can still put text in
the source text that differs from what the page shows; only reading the page by OCR and
comparing would catch that. Light grey text (0.85 on white) counts as visible.

In the source text of a PDF read partly by OCR, marker lines (`[page 1: text layer]`,
`[page 2: OCR]`) tell grounding how each part was read, also when OCR gave nothing:
OCR parts are searched with OCR tolerance, text-layer parts exactly
(`extraction/source_parts.py`). A page cannot mark its own text: marker lines in a
page's text, or in a model transcript the evaluation adds, are removed first.

- Time: one deadline per file, the text stage timeout less a margin (5 s, at most a
  tenth), covers the PDF reading (at most 60 s), the wait for an OCR slot and OCR of all
  pages (at most `OCR_TIMEOUT_SECONDS`), so the handler answers before the runner would
  cancel it. The OCR child gets the time left as its budget, shared by the pages: pages
  that no longer fit after the first are not read (their values stay `uncertain`).
- OCR slots: at most `OCR_CONCURRENCY` OCR jobs at once per worker process (default: its
  CPUs; Tesseract runs on one core per job); the other files wait for a slot.
- Errors: another type is `unsupported_file_type`, a file that breaks its own format
  (also one pdfium or Pillow refuses) `corrupt_file` (both Fail); a missing stored file
  is `file_not_found`, a reader that ran out of time (no slot or no answer before the
  deadline included) `stage_timeout`, a crashed reader `unexpected_error` (all Retry).
  OCR that still times out or crashes on the last attempt does not fail the document: it
  goes on without OCR text, so its fields stay `uncertain` and a person checks it.
- `customer_email` and `trainee_request` have no extractor before stage 6: extract
  returns `Advance(NEEDS_REVIEW, findings=(Finding(code=NO_EXTRACTOR_FOR_TYPE,
  passed=False),))`.
- Field states: one aggregated `Finding(code=FIELD_STATE, field=<path>,
  field_state=...)` per extracted field, by precedence rule_failed > uncertain >
  confirmed (`pipeline/stages/validate.py`). Its `params.basis` says why:
  - `xml`: a KSeF XML document; every field the parser read is `confirmed`;
  - `source_text`: the value is written in the source text (`extraction.grounding`:
    every printed form of a date, amount, NIP, name ...), with `start` and `end`, the
    evidence's character offsets in `source_text`. For an `image` the source text is
    Tesseract's OCR, a mechanism independent of the model, read with OCR tolerance
    (lost diacritics, amounts without their decimal separator);
  - `rule` (with `rule`, the rule's code): a passed rule vouched for a value that is not
    grounded: an identifier whose checksum passed (`seller_nip`, `buyer_nip`,
    `bank_account`, `buyer_organization`), or a short value (fewer than 4 letters and
    digits: a quantity `1`, a rate `23`, `0,00`, a line number) tied by a passed
    arithmetic rule (`line_net_value`, `rate_totals`, `totals`, `line_positions`) to
    values of the same row or sum that are all grounded. Never a `zw` or `0 KR` rate:
    the VAT arithmetic is the same for both, so such a rate is confirmed only by its own
    printing. A failed rule's field is `rule_failed` with `basis=rule` too;
  - no `basis`: `uncertain` (not found and not vouched for), or `model_judgement` for a
    field of the kind `JUDGEMENT` (not in a text by nature; no invoice field has it
    yet), which does not block approval.

  Short values count as grounded only near their label or their row's anchor (the
  line's name), so a stray `1` elsewhere on the page proves nothing. A document without
  source text (an image Tesseract could not read) has no grounded field and always goes
  to a person.

  Being printed somewhere is not enough: an invoice prints several dates, amounts, NIPs
  and accounts, so `extraction.grounding` binds a value to its role. A line's unit,
  quantity, price and net value must sit in the row of the line's own name (when that
  name is found); a date after its own label (the label's window ends at the next date
  label; without its label, outside the other dates' windows); the seller's and the
  buyer's name, NIP and address in their party's section (when the text has one); the
  payment account, when the text holds several valid account numbers, is the first one
  after an account label ("Numer rachunku"). A long value found only in another role's
  place is `Grounding.contradicted`: not grounded, and no rule vouches for it (a seller
  NIP that is the buyer's stays `uncertain` even though its checksum passes).

  `payment.paid` needs proof as well, since the words are printed on paid and unpaid
  invoices alike: `true` needs "do zapłaty" followed by 0, or "zapłacono" followed by
  the gross amount, and no amount left to pay; `false` needs an amount above 0 to pay or
  a due date, and no such proof of payment.
- The workers consume only the stages `build_handlers()` returns.

## Export (stage 6)

- An APPROVED document of a type with an exporter (`export.has_exporter`, invoices) goes
  on to `export`; for every other type APPROVED is final. Every writer of APPROVED queues
  it in its own transaction with `export.schedule.enqueue_export` (the runner after
  `validate`) or `enqueue_export_after_approval` (the review action "approve", stage 4),
  which also creates the `exports` row (`pending`).
- The handler (`pipeline/stages/export.py`) makes one webhook attempt (contract
  `docs/webhook.md`, client `export/webhook.py`) and returns `Advance(EXPORTED)`, `Retry`
  (timeout, connection error, 408/425/429, 5xx) or `Fail` (any other 4xx), each with
  `http_status`. A `Retry` may carry `retry_after` (a `Retry-After` on 429/503): the
  runner then uses the first retry queue whose delay is at least that long (at most
  `retry.120s`); the attempt still counts.
- For `export` runs the runner also calls `export.schedule.record_export_attempt` in the
  same transaction: `exports.status` (`delivered`, `retrying`, `failed`), `http_status`,
  `attempts + 1`, the error, `last_attempt_at`, `delivered_at`.
- The delivery id (`X-Mailroom-Delivery`) is `delivery_id_for(document_id)` (UUIDv5):
  the same for every scheduled retry and every manual "retry".
- The handler reads when and by whom the document was approved through
  `ctx.lookups.approval` (`ApprovalLookups`, implemented by the runner's lookups).

A review reason is a `Finding(code=..., passed=False)` attached to the `Advance` to
NEEDS_REVIEW (`UNKNOWN_DOC_TYPE`, `FAKE_PROVIDER_UNKNOWN_FILE`, `UNSUPPORTED_VARIANT`,
`INVALID_MODEL_ANSWER`, `INVALID_EXTRACTION`, or the failing rule's code). Rule problems
from `domain.rules.consistency` map to findings as `code=problem.code`,
`kind=problem.kind`, `field=problem.field`, `params=problem.params`,
`field_state=FieldState.RULE_FAILED`.

Codes of the model stages (classify and extract share `classify.ask_model`):

| Code | Result | When |
|---|---|---|
| `invalid_model_answer` | review finding (NEEDS_REVIEW) | the model's answer stayed unusable (not JSON, not an allowed type) after `LLM_CORRECTION_ATTEMPTS` correction requests |
| `invalid_extraction` (kind `model`) | review finding | JSON that `Invoice` refuses; the validation messages are in the params |
| `llm_request_rejected` | Fail | the model server refused this request (HTTP 4xx, e.g. a document too long for the context) |
| `llm_provider_not_configured` | Fail | unknown provider, wrong base URL or key, a model the server does not have, no fake manifest |
| `llm_provider_unavailable` | Retry | no connection, a timeout, HTTP 5xx or 429, no answer before the stage deadline |
| `corrupt_file` | Fail | no page images can be made from the file for the vision model |

## The runner (A)

For each delivery on `q.<stage>`:

1. Parse with `parse_stage_message`. A body that does not parse is rejected with
   `requeue=False` (the stage queue dead-letters it to `q.dead`) and logged.
2. Bind `correlation_id`, `document_id`, `stage`, `attempt` to the structlog context.
3. Read the document (short read-only transaction). Missing, its status is not
   `STAGE_INPUT[stage]`, or its `version` is not `message.version`: a duplicate or
   outdated message. Record a `skipped` stage run if the document exists, ack, done.
4. Call the handler outside any transaction, with a `StageContext`, inside
   `asyncio.timeout(stage timeout)` (expired: `Retry(STAGE_TIMEOUT)`). Model stages
   (classify, extract) also hold a per-process `asyncio.Semaphore(1)`, so a worker
   sends one model request at a time whatever its prefetch.
5. In one transaction (the new version is `message.version + 1`):
   - **Advance**: check `is_stage_success(stage, status)` (otherwise handle it as
     `Fail(INVALID_STAGE_RESULT)`); `UPDATE documents SET status=..., <updates>,
     failed_stage=NULL, version=version+1 WHERE id=:id AND status=:expected AND
     version=:message_version` (NUL stripped from `source_text`); delete the
     `validation_results` of this stage and of every later one, insert the findings;
     insert a `stage_runs` row (`ok`); `enqueue_event(status_changed)`; if
     `next_stage(new_status)` is a stage, `enqueue_stage(StageMessage(document_id, next,
     attempt=1, same correlation_id, version=new version))`.
   - **Retry**: `exchange = retry_exchange_for(message.attempt)`. Not None: guarded
     update setting `last_error_code`/`last_error` (status unchanged, version+1),
     `stage_runs` row (`retry`), `enqueue_stage(message.retried(version=new version),
     exchange=exchange)`. None (retries exhausted): handle it as Fail with the same code.
   - **Fail**: guarded update to `FAILED` with `failed_stage=stage`,
     `last_error_code`, `last_error`; `stage_runs` row (`failed`); event; and a copy of
     the message to `dead` via `enqueue(exchange=DEAD_EXCHANGE, routing_key=
     stage_routing_key(stage), payload=message, headers={"x-error-code": code})`.
   - The guarded `UPDATE` matching zero rows means another delivery won: roll back,
     ack, nothing else.
6. Ack only after the commit. If the transaction fails, the cause decides (classified
   by what is behind SQLAlchemy's wrapper: asyncpg reports most data errors as a plain
   `DBAPIError`):
   - a connection problem (`runner.is_connection_error`: refused, reset or closed
     connection, timeout, SQLSTATE class 08, 40, 53, 55, 57 or 58): nothing was
     written; wait (1 s, doubling per consecutive error up to 30 s), then nack with
     `requeue=True`. The status and version guard makes the redelivery safe;
   - anything else, above all data the database or the driver refuses
     (`runner.is_data_error`: SQLSTATE class 22 or 23, a value the driver cannot
     encode such as a lone surrogate, a value that could not be bound): the same write
     would fail again; record `Fail(INVALID_STAGE_RESULT)` in a fresh transaction
     (FAILED, `failed_stage`) and ack, so it cannot loop.

Versions: every writer of a stage message sets `StageMessage.version` to the version its
own write gave the document: intake 1, the runner `seen + 1` (Advance and Retry), the
manual retry and the reclassification `v + 1`. So at most one message per document is
live; anything older (a duplicate, a retry chain overtaken by a manual action) is
skipped.

Prefetch: `worker-llm` (classify, extract) 1, `worker-io` (text, validate, export) 10.
One channel per consumed queue, each set up by its own `broker.run_setup(...)` (open the
channel, `set_qos`, `declare_topology(channel)`, `consume` last). `run_setup` closes the
channels a failed attempt opened, so nothing is left behind or restored twice.

`stage_runs.started_at` is taken before the handler is called, `finished_at` before the
commit; `attempt` is `message.attempt`; `model` comes from the result.

**Manual retry** ("Ponów", `pipeline/actions.retry_document`, used by the API later):
in the caller's transaction, guarded `UPDATE ... SET status=retry_status(failed_stage),
failed_stage=NULL, version=version+1 WHERE id=:id AND status='FAILED' AND
version=:seen`, then `enqueue_stage(StageMessage(stage=failed_stage, attempt=1,
correlation_id=uuid4(), version=v+1))` and a status event. `last_error*` stay as history.

**Reclassification** (`pipeline/actions.reclassify_document`, a person picks the type of
a NEEDS_REVIEW document): guarded update to CLASSIFIED with `doc_type`, `department`,
`extracted=NULL`, `final=NULL`, version+1; delete the findings of classify and of every
later stage; queue `extract` (attempt 1, new correlation id, `version=v+1`) and a status
event.

**Stuck documents** (`pipeline/actions.requeue_stuck_document`, an admin's "Retry" in
stage 4): a document in RECEIVED, TEXT_READY, CLASSIFIED or EXTRACTED whose `updated_at`
is older than the caller's threshold (15 minutes, `review.actions.STUCK_AFTER`) lost its
message for good (e.g. a purged queue). Guarded update (same status, version+1,
`updated_at` now), the status's stage queued with attempt 1 and a new correlation id, and
a status event with the unchanged status. There is no automatic sweeper.

All three actions take an optional `expected_version` (the version the person acted on;
`DocumentVersionConflictError` when it differs) and fill the event's `version`,
`previous_department` and `uploaded_by` (`messaging/events.py`). The REST endpoints call
them through `review.actions`, which also checks the caller's scope and role.

## Retry policy

- Attempt 1 is the first delivery. A retryable failure of attempt n (n = 1, 2, 3) is
  re-published to `retry.5s`, `retry.30s`, `retry.120s` as attempt n + 1; it waits there
  and comes back to `q.<stage>` with its routing key. A failure of attempt 4
  (`MAX_ATTEMPTS`) is final: FAILED, `failed_stage` set, a copy in `q.dead` (kept 7 days).
- `Fail` results go to FAILED at once, also with a copy in `q.dead`.
- The database is the source of truth; `q.dead` is for diagnosis only.

## The outbox relay (A)

`SELECT ... FROM outbox WHERE published_at IS NULL ORDER BY attempts, id LIMIT n FOR
UPDATE SKIP LOCKED`, publish each row on a channel with publisher confirms, then set
`published_at` in the same transaction. Properties: `content_type=application/json`,
persistent delivery, `message_id="outbox-<id>"`, `correlation_id` from the payload when
it has one, `headers` from the row. A failed publish increments `attempts`, sets
`last_error` and ends the pass; the row stays unpublished (ordering by `attempts` keeps
one failing row from blocking the rest). Polls with a short pause that grows while idle
(0.2 s to 2 s); several relays may run at once (`SKIP LOCKED`). Run with
`python -m digital_mailroom.messaging.relay`; the workers with
`python -m digital_mailroom.pipeline.worker --pool io|llm`. Both touch a heartbeat file
that the Compose healthcheck reads (`python -m digital_mailroom.liveness`).

## Intake (B)

`POST /api/documents` (multipart, one file) -> `202 {"id": ...}`; the same bytes again
-> `409 {"code": "duplicate_document", "id": <existing id>}`.

1. Read the upload (with a size limit), compute the SHA-256 (lower-case hex).
2. Write the file to `DATA_DIR / stored_path_for(sha256, extension)`, i.e.
   `/data/documents/<first 2 hex digits>/<sha256><ext>`, atomically (temporary file in
   the same directory, then `os.replace`). Writing the same digest twice is harmless.
3. In one transaction: insert the `Document` (`status=RECEIVED`, `stored_path`,
   `original_filename`, `content_type`, `size_bytes`,
   `reference_date=intake_reference_date(now)`), then
   `enqueue_stage(StageMessage(document_id, Stage.TEXT, attempt=1, correlation_id=uuid4(),
   version=1))`
   and `enqueue_event(document_created(document_id, version=1, uploaded_by=...))`
   (`uploaded_by`: the signed-in uploader, stored on the document too). A unique
   violation on `sha256` is the 409 (look up the existing id).

The seed uploads every file listed in `settings.examples_dir / "manifest.jsonl"` through
the same intake service (idempotent: duplicates are skipped).

## Rules (C)

- `reference_date` is the intake date in `Europe/Warsaw` (`intake_reference_date`);
  rules never read the clock. Tests and the evaluation pass a fixed date.
- Amount checks use `consistency_problems(invoice)` with its default 1-grosz tolerance
  (`DEFAULT_TOLERANCE`).
- Invoice rules beyond consistency: buyer NIP is `ORGANIZATION_NIP`; issue date not after
  `reference_date`; duplicate (same seller NIP and number on another, non-rejected
  invoice, via `ctx.lookups.invoice_duplicates`).

## The `fake` model provider (C)

With `LLM_PROVIDER=fake` no model is called; answers come from
`settings.examples_dir / "manifest.jsonl"` (mounted read-only into the workers).

- Lookup key: the invoice number. An entry matches when its `expected.number` occurs in
  the document's `source_text` (for images the OCR text) as a whole token (not inside a
  longer number); exactly one entry must match. Without a text match (OCR missed the
  number), fall back to the file's `sha256`. The number comes first because PDF and JPEG bytes depend on
  library versions in the image.
- A match answers classification with the entry's `doc_type` and extraction with its
  `expected` record (without `defects`), `model="fake"`.
- No match: classify returns `Advance(NEEDS_REVIEW, updates=DocumentUpdates(
  doc_type=DocType.UNKNOWN), findings=(Finding(code=FAKE_PROVIDER_UNKNOWN_FILE,
  passed=False),))`. Never `FAILED`.
- KSeF XML never reaches the model in any mode: it is classified and extracted
  deterministically (`parse_fa3`), so own XML files work fully with `fake`.

## Events

`DocumentEvent{type, document_id, status, department, at, version, previous_department,
uploaded_by}` on `events` (topic), routing key = `type` (`document.created`,
`document.status_changed`). The API binds an exclusive queue per instance with
`document.#` and forwards each event to the WebSockets that may see it
(`docs/api/events.md`).

- `version`: the document's version after the change (what GraphQL then returns as
  `Document.version`; the panel ignores events that are not newer than what it has).
- `department`: the department after the change; `previous_department`: the department
  right before it, set even when the change kept it (None means "it had none"). A
  reviewer who could see the document before but not after gets `document.removed`.
- `uploaded_by`: `documents.uploaded_by` (None for the seed), for the reviewer's "own
  uploads without a department" rule (`api/scope.py`).

Build events with `messaging/events.py`: `document_created(...)` (intake) and
`status_changed(...)` (the runner, the review and retry actions), never by hand. Read
`version`, `department` and `uploaded_by` from the guarded UPDATE's `RETURNING` clause.
