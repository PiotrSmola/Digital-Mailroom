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
  `findings` replace this stage's earlier rows in `validation_results`.
- `Retry(error_code, message)`: a transient problem (timeout, model not reachable).
- `Fail(error_code, message)`: permanent (corrupt or unsupported file); no retry.

Handlers:

- never open a database session, never publish, never sleep for retries;
- read the file with `document.file_path(ctx.data_dir)`, never with a path of their own;
- use `ctx.lookups` for the read-only queries they need (the invoice duplicate check);
- may raise: the runner treats any exception as `Retry(UNEXPECTED_ERROR, repr(exc))`;
- do not emit events: the runner emits `document.status_changed` for every status change;
- record a `model` name (`fake`, the LM Studio model id) when they called a model.

What each stage sets:

| Stage | Input | Success | Sets |
|---|---|---|---|
| text | RECEIVED | TEXT_READY | `content_kind`, `source_text` (none for XML and plain images in stage 2: Tesseract is stage 3) |
| classify | TEXT_READY | CLASSIFIED, or NEEDS_REVIEW for `unknown` | `doc_type`, `department` (invoice -> `accounting`) |
| extract | CLASSIFIED | EXTRACTED, or NEEDS_REVIEW (`unsupported_variant`, `fake_provider_unknown_file`) | `extracted` (JSON of `Invoice`, amounts as strings) |
| validate | EXTRACTED | APPROVED (all rules passed, no `uncertain` field) or NEEDS_REVIEW | `final` = `extracted` when APPROVED; findings with field states |
| export | APPROVED | EXPORTED | stage 6; in stage 2 `next_stage(APPROVED)` is None, APPROVED is final |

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
3. Read the document (short read-only transaction). Missing, or its status is not
   `STAGE_INPUT[stage]`: a duplicate or stale message. Record a `skipped` stage run if
   the document exists, ack, done.
4. Call the handler outside any transaction, with a `StageContext`.
5. In one transaction:
   - **Advance**: check `is_stage_success(stage, status)` (otherwise handle it as
     `Fail(INVALID_STAGE_RESULT)`); `UPDATE documents SET status=..., <updates>,
     failed_stage=NULL, version=version+1 WHERE id=:id AND status=:expected AND
     version=:seen`; replace this stage's `validation_results`; insert a `stage_runs` row
     (`ok`); `enqueue_event(status_changed)`; if `next_stage(new_status)` is a stage,
     `enqueue_stage(StageMessage(document_id, next, attempt=1, same correlation_id))`.
   - **Retry**: `exchange = retry_exchange_for(message.attempt)`. Not None: guarded
     update setting `last_error_code`/`last_error` (status unchanged, version+1),
     `stage_runs` row (`retry`), `enqueue_stage(message.retried(), exchange=exchange)`.
     None (retries exhausted): handle it as Fail with the same code.
   - **Fail**: guarded update to `FAILED` with `failed_stage=stage`,
     `last_error_code`, `last_error`; `stage_runs` row (`failed`); event; and a copy of
     the message to `dead` via `enqueue(exchange=DEAD_EXCHANGE, routing_key=
     stage_routing_key(stage), payload=message, headers={"x-error-code": code})`.
   - The guarded `UPDATE` matching zero rows means another delivery won: roll back,
     ack, nothing else.
6. Ack only after the commit. If the transaction fails (database down), nack with
   `requeue=True`; the status guard makes the redelivery safe.

Prefetch: `worker-llm` (classify, extract) 1, `worker-io` (text, validate, export) 10.
Set the consumers up through `broker.run_setup(...)` after `declare_topology(channel)`.

`stage_runs.started_at` is taken before the handler is called, `finished_at` before the
commit; `attempt` is `message.attempt`; `model` comes from the result.

**Manual retry** ("Ponów", `pipeline/actions.py`, used by the API later): in one
transaction, guarded `UPDATE ... SET status=retry_status(failed_stage),
failed_stage=NULL, version=version+1 WHERE id=:id AND status='FAILED'`, then
`enqueue_stage(StageMessage(stage=failed_stage, attempt=1, correlation_id=uuid4()))`
and a status event.

## Retry policy

- Attempt 1 is the first delivery. A retryable failure of attempt n (n = 1, 2, 3) is
  re-published to `retry.5s`, `retry.30s`, `retry.120s` as attempt n + 1; it waits there
  and comes back to `q.<stage>` with its routing key. A failure of attempt 4
  (`MAX_ATTEMPTS`) is final: FAILED, `failed_stage` set, a copy in `q.dead` (kept 7 days).
- `Fail` results go to FAILED at once, also with a copy in `q.dead`.
- The database is the source of truth; `q.dead` is for diagnosis only.

## The outbox relay (A)

`SELECT ... FROM outbox WHERE published_at IS NULL ORDER BY id LIMIT n FOR UPDATE SKIP
LOCKED` (index `ix_outbox_unpublished`), publish each row on a channel with publisher
confirms, then set `published_at` in the same transaction. Properties:
`content_type=application/json`, persistent delivery, `message_id="outbox-<id>"`,
`correlation_id` from the payload when it has one, `headers` from the row. A failed
publish increments `attempts` and sets `last_error`; the row stays unpublished. Wake up
on a short poll interval (LISTEN/NOTIFY is optional).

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
   `enqueue_stage(StageMessage(document_id, Stage.TEXT, attempt=1, correlation_id=uuid4()))`
   and `enqueue_event(DocumentEvent(type=CREATED, status=RECEIVED, ...))`. A unique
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

`DocumentEvent{type, document_id, status, department, at}` on `events` (topic), routing
key = `type` (`document.created`, `document.status_changed`). The API (stage 4) binds an
exclusive queue per instance with `document.#`.
