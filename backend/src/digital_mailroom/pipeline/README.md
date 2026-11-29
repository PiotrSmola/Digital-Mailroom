# Pipeline contracts (stage 2)

How intake, the stage runner and the stage handlers fit together. The shared pieces are
code, not prose: read them first.

| Piece | Module |
|---|---|
| Statuses, stages, allowed transitions, `next_stage`, `can_transition` | `domain/status.py` |
| Content kinds, document types, field states | `domain/document.py` |
| Tables `documents`, `stage_runs`, `validation_results`, `outbox` | `db/models.py`, migration `0002` |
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
  event loop. Native code that may hang, crash or is not thread-safe (pdfium; Tesseract
  in stage 3) runs in a child process instead, `pipeline.isolation.run_isolated(fn,
  *args, timeout=...)`, which kills the child on its timeout or when the handler is
  cancelled (a thread cannot be stopped, and a lock it held would block every later
  call);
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
| text | RECEIVED | TEXT_READY | `content_kind` (from the `content_type` intake stored; bytes that contradict it are `corrupt_file`), `source_text` (none for XML and plain images in stage 2: Tesseract is stage 3) |
| classify | TEXT_READY | CLASSIFIED, or NEEDS_REVIEW for `unknown` | `doc_type`, `department` (invoice -> `accounting`) |
| extract | CLASSIFIED | EXTRACTED, or NEEDS_REVIEW (`unsupported_variant`, `fake_provider_unknown_file`, `no_extractor_for_type`) | `extracted` (JSON of `Invoice`, amounts as strings) |
| validate | EXTRACTED | APPROVED (all rules passed, no `uncertain` field) or NEEDS_REVIEW | `final` = `extracted` when APPROVED; findings with field states |
| export | APPROVED | EXPORTED | stage 6; in stage 2 `next_stage(APPROVED)` is None, APPROVED is final |

- `customer_email` and `trainee_request` have no extractor before stage 6: extract
  returns `Advance(NEEDS_REVIEW, findings=(Finding(code=NO_EXTRACTOR_FOR_TYPE,
  passed=False),))`.
- Field states: one aggregated `Finding(code=FIELD_STATE, field=<path>,
  field_state=...)` per extracted field, by precedence rule_failed > uncertain >
  confirmed. Stage 2 has no grounding in the source text yet, so a field of a non-XML
  document that no rule confirmed is `uncertain`: PDFs and images end in NEEDS_REVIEW in
  stage 2; KSeF XML fields are confirmed by the parser.
- The workers consume only the stages `build_handlers()` returns (no export in stage 2).

A review reason is a `Finding(code=..., passed=False)` attached to the `Advance` to
NEEDS_REVIEW (`UNKNOWN_DOC_TYPE`, `FAKE_PROVIDER_UNKNOWN_FILE`, `UNSUPPORTED_VARIANT`,
or the failing rule's code). Rule problems from `domain.rules.consistency` map to
findings as `code=problem.code`, `kind=problem.kind`, `field=problem.field`,
`params=problem.params`, `field_state=FieldState.RULE_FAILED`.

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
  the document's `source_text` as a whole token (not inside a longer number); exactly one
  entry must match. Without a text match (images have no text before stage 3), fall back
  to the file's `sha256`. The number comes first because PDF and JPEG bytes depend on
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
