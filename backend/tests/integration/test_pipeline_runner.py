"""The stage runner against the database, with stub handlers and without a broker.

`StageRunner.process` returns what to do with a delivery; these tests check that and
every row the runner writes (document, stage runs, findings, outbox).
"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Mapping
from datetime import date
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digital_mailroom.config import Settings
from digital_mailroom.db.models import (
    Department,
    Document,
    OutboxMessage,
    StageRun,
    ValidationResult,
)
from digital_mailroom.db.session import create_engine, create_session_factory
from digital_mailroom.domain.document import ContentKind, DocType, FieldState
from digital_mailroom.domain.status import DocumentStatus, Stage, StageOutcome
from digital_mailroom.messaging.messages import (
    DocumentEvent,
    DocumentEventType,
    StageMessage,
)
from digital_mailroom.messaging.outbox import enqueue_stage
from digital_mailroom.messaging.topology import DEAD_EXCHANGE, MAX_ATTEMPTS
from digital_mailroom.pipeline.actions import (
    DocumentNotFoundError,
    DocumentNotReclassifiableError,
    DocumentNotRetryableError,
    reclassify_document,
    retry_document,
)
from digital_mailroom.pipeline.contracts import (
    INVALID_STAGE_RESULT,
    STAGE_TIMEOUT,
    UNEXPECTED_ERROR,
    Advance,
    DocumentSnapshot,
    DocumentUpdates,
    Fail,
    Finding,
    Retry,
    StageContext,
    StageHandler,
    StageResult,
)
from digital_mailroom.pipeline.runner import (
    DatabaseLookups,
    Disposition,
    StageRunner,
    is_connection_error,
    is_data_error,
)

Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
async def session_factory(migrated_database: Settings) -> AsyncIterator[Factory]:
    engine = create_engine(migrated_database)
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


async def _add_document(factory: Factory, **values: Any) -> uuid.UUID:
    fields: dict[str, Any] = {
        "sha256": uuid.uuid4().hex * 2,
        "original_filename": "invoice.xml",
        "stored_path": "documents/00/x.xml",
        "content_type": "application/xml",
        "size_bytes": 10,
        "reference_date": date(2026, 11, 23),
    }
    fields.update(values)
    async with factory() as session, session.begin():
        document = Document(**fields)
        session.add(document)
        await session.flush()
        return document.id


def _message(
    document_id: uuid.UUID, stage: Stage, attempt: int = 1, version: int = 1
) -> StageMessage:
    return StageMessage(
        document_id=document_id,
        stage=stage,
        attempt=attempt,
        correlation_id=uuid.uuid4(),
        version=version,
    )


def _runner(
    factory: Factory, settings: Settings, handlers: Mapping[Stage, StageHandler]
) -> StageRunner:
    return StageRunner(
        settings=settings, session_factory=factory, handlers=handlers, requeue_delay=0
    )


def _returning(result: StageResult) -> StageHandler:
    async def handler(ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        return result

    return handler


async def _document(factory: Factory, document_id: uuid.UUID) -> Document:
    async with factory() as session:
        document = await session.get(Document, document_id)
        assert document is not None
        return document


async def _runs(factory: Factory, document_id: uuid.UUID) -> list[StageRun]:
    async with factory() as session:
        statement = select(StageRun).where(StageRun.document_id == document_id)
        return list((await session.scalars(statement.order_by(StageRun.id))).all())


async def _outbox(factory: Factory) -> list[OutboxMessage]:
    async with factory() as session:
        statement = select(OutboxMessage).order_by(OutboxMessage.id)
        return list((await session.scalars(statement)).all())


async def _findings(factory: Factory, document_id: uuid.UUID) -> list[ValidationResult]:
    async with factory() as session:
        statement = select(ValidationResult).where(ValidationResult.document_id == document_id)
        return list((await session.scalars(statement.order_by(ValidationResult.id))).all())


# --------------------------------------------------------------------------- advance


async def test_advance_updates_the_document_and_queues_the_next_stage(
    session_factory: Factory, settings: Settings
) -> None:
    document_id = await _add_document(session_factory)
    result = Advance(
        DocumentStatus.TEXT_READY,
        updates=DocumentUpdates(
            content_kind=ContentKind.TEXT, source_text="FV/1/2026", page_count=2
        ),
        model=None,
    )
    runner = _runner(session_factory, settings, {Stage.TEXT: _returning(result)})
    message = _message(document_id, Stage.TEXT)

    assert await runner.process(Stage.TEXT, message.to_json_bytes()) is Disposition.ACK

    document = await _document(session_factory, document_id)
    assert document.status is DocumentStatus.TEXT_READY
    assert document.content_kind is ContentKind.TEXT
    assert document.page_count == 2
    assert document.source_text == "FV/1/2026"
    assert document.version == 2
    [run] = await _runs(session_factory, document_id)
    assert (run.stage, run.outcome, run.attempt) == (Stage.TEXT, StageOutcome.OK, 1)
    assert run.correlation_id == message.correlation_id
    assert run.finished_at >= run.started_at
    event_row, next_row = await _outbox(session_factory)
    event = DocumentEvent.model_validate(event_row.payload)
    assert (event.type, event.status) == (
        DocumentEventType.STATUS_CHANGED,
        DocumentStatus.TEXT_READY,
    )
    assert (next_row.exchange, next_row.routing_key) == ("pipeline", "stage.classify")
    assert StageMessage.model_validate(next_row.payload) == StageMessage(
        document_id=document_id,
        stage=Stage.CLASSIFY,
        attempt=1,
        correlation_id=message.correlation_id,
        version=2,
    )


async def test_advance_replaces_the_stage_findings_and_ends_at_approved(
    session_factory: Factory, settings: Settings
) -> None:
    document_id = await _add_document(
        session_factory,
        status=DocumentStatus.EXTRACTED,
        doc_type=DocType.INVOICE,
        department=Department.ACCOUNTING,
        extracted={"number": "FV/1"},
    )
    async with session_factory() as session, session.begin():
        session.add_all(
            [
                ValidationResult(
                    document_id=document_id, stage=Stage.VALIDATE, code="old", passed=False
                ),
                ValidationResult(
                    document_id=document_id, stage=Stage.CLASSIFY, code="kept", passed=True
                ),
            ]
        )
    findings = (
        Finding(code="totals", passed=True, field="total", field_state=FieldState.CONFIRMED),
        Finding(code="seller_nip", passed=True, kind="checksum", params={"n": 1}),
    )
    result = Advance(
        DocumentStatus.APPROVED,
        updates=DocumentUpdates(final={"number": "FV/1"}),
        findings=findings,
    )
    runner = _runner(session_factory, settings, {Stage.VALIDATE: _returning(result)})

    message = _message(document_id, Stage.VALIDATE)
    assert await runner.process(Stage.VALIDATE, message.to_json_bytes()) is Disposition.ACK

    document = await _document(session_factory, document_id)
    assert document.status is DocumentStatus.APPROVED
    assert document.final == {"number": "FV/1"}
    rows = await _findings(session_factory, document_id)
    assert sorted((row.stage, row.code) for row in rows) == [
        (Stage.CLASSIFY, "kept"),
        (Stage.VALIDATE, "seller_nip"),
        (Stage.VALIDATE, "totals"),
    ]
    nip = next(row for row in rows if row.code == "seller_nip")
    assert (nip.kind, nip.params) == ("checksum", {"n": 1})
    # An approved invoice goes on to `export` (stage 6): the event and the export message.
    event_row, export_row = await _outbox(session_factory)
    assert export_row.routing_key == "stage.export"
    assert StageMessage.model_validate(export_row.payload).version == document.version
    event = DocumentEvent.model_validate(event_row.payload)
    assert (event.status, event.department) == (DocumentStatus.APPROVED, Department.ACCOUNTING)


async def test_a_status_the_stage_may_not_produce_fails_the_document(
    session_factory: Factory, settings: Settings
) -> None:
    document_id = await _add_document(session_factory)
    runner = _runner(
        session_factory, settings, {Stage.TEXT: _returning(Advance(DocumentStatus.APPROVED))}
    )
    message = _message(document_id, Stage.TEXT)
    assert await runner.process(Stage.TEXT, message.to_json_bytes()) is Disposition.ACK

    document = await _document(session_factory, document_id)
    assert document.status is DocumentStatus.FAILED
    assert document.last_error_code == INVALID_STAGE_RESULT


# ---------------------------------------------------------------------- duplicates


async def test_a_duplicate_message_is_skipped_without_changes(
    session_factory: Factory, settings: Settings
) -> None:
    document_id = await _add_document(session_factory)
    calls = 0

    async def handler(ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        nonlocal calls
        calls += 1
        return Advance(DocumentStatus.TEXT_READY)

    runner = _runner(session_factory, settings, {Stage.TEXT: handler})
    body = _message(document_id, Stage.TEXT).to_json_bytes()

    assert await runner.process(Stage.TEXT, body) is Disposition.ACK
    outbox_after_first = len(await _outbox(session_factory))
    assert await runner.process(Stage.TEXT, body) is Disposition.ACK

    assert calls == 1
    document = await _document(session_factory, document_id)
    assert (document.status, document.version) == (DocumentStatus.TEXT_READY, 2)
    assert [run.outcome for run in await _runs(session_factory, document_id)] == [
        StageOutcome.OK,
        StageOutcome.SKIPPED,
    ]
    assert len(await _outbox(session_factory)) == outbox_after_first


async def test_concurrent_deliveries_of_one_message_write_one_result(
    session_factory: Factory, settings: Settings
) -> None:
    document_id = await _add_document(session_factory)
    both_running = asyncio.Barrier(2)

    async def handler(ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        await asyncio.wait_for(both_running.wait(), timeout=10)
        return Advance(DocumentStatus.TEXT_READY)

    runner = _runner(session_factory, settings, {Stage.TEXT: handler})
    body = _message(document_id, Stage.TEXT).to_json_bytes()

    results = await asyncio.gather(
        runner.process(Stage.TEXT, body), runner.process(Stage.TEXT, body)
    )

    assert list(results) == [Disposition.ACK, Disposition.ACK]
    document = await _document(session_factory, document_id)
    assert (document.status, document.version) == (DocumentStatus.TEXT_READY, 2)
    assert [run.outcome for run in await _runs(session_factory, document_id)] == [StageOutcome.OK]
    routing_keys = [row.routing_key for row in await _outbox(session_factory)]
    assert routing_keys.count("stage.classify") == 1


async def test_a_message_for_a_missing_document_is_acknowledged(
    session_factory: Factory, settings: Settings
) -> None:
    runner = _runner(
        session_factory, settings, {Stage.TEXT: _returning(Advance(DocumentStatus.TEXT_READY))}
    )
    body = _message(uuid.uuid4(), Stage.TEXT).to_json_bytes()
    assert await runner.process(Stage.TEXT, body) is Disposition.ACK
    assert await _outbox(session_factory) == []


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b'{"document_id": "x", "stage": "text"}',
        _message(uuid.uuid4(), Stage.CLASSIFY).to_json_bytes(),  # on q.text: wrong stage
    ],
)
async def test_an_unusable_body_is_rejected(
    session_factory: Factory, settings: Settings, body: bytes
) -> None:
    runner = _runner(
        session_factory, settings, {Stage.TEXT: _returning(Advance(DocumentStatus.TEXT_READY))}
    )
    assert await runner.process(Stage.TEXT, body) is Disposition.REJECT


# ------------------------------------------------------------------ retry and fail


async def test_a_handler_exception_schedules_a_retry(
    session_factory: Factory, settings: Settings
) -> None:
    document_id = await _add_document(session_factory)

    async def handler(ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        raise RuntimeError("boom")

    runner = _runner(session_factory, settings, {Stage.TEXT: handler})
    message = _message(document_id, Stage.TEXT)
    assert await runner.process(Stage.TEXT, message.to_json_bytes()) is Disposition.ACK

    document = await _document(session_factory, document_id)
    assert document.status is DocumentStatus.RECEIVED
    assert document.version == 2
    assert document.last_error_code == UNEXPECTED_ERROR
    assert document.last_error == "RuntimeError('boom')"
    [run] = await _runs(session_factory, document_id)
    assert (run.outcome, run.error_code) == (StageOutcome.RETRY, UNEXPECTED_ERROR)
    [row] = await _outbox(session_factory)  # no event: the status did not change
    assert (row.exchange, row.routing_key) == ("retry.5s", "stage.text")
    assert StageMessage.model_validate(row.payload) == message.retried(version=2)


@pytest.mark.parametrize(("attempt", "exchange"), [(2, "retry.30s"), (3, "retry.120s")])
async def test_later_retries_wait_longer(
    session_factory: Factory, settings: Settings, attempt: int, exchange: str
) -> None:
    document_id = await _add_document(session_factory)
    runner = _runner(
        session_factory, settings, {Stage.TEXT: _returning(Retry("model_timeout", "slow"))}
    )
    message = _message(document_id, Stage.TEXT, attempt=attempt)
    assert await runner.process(Stage.TEXT, message.to_json_bytes()) is Disposition.ACK
    [row] = await _outbox(session_factory)
    assert row.exchange == exchange
    assert StageMessage.model_validate(row.payload).attempt == attempt + 1


async def test_the_last_attempt_fails_the_document_and_copies_the_message_to_dead(
    session_factory: Factory, settings: Settings
) -> None:
    document_id = await _add_document(
        session_factory, status=DocumentStatus.TEXT_READY, department=Department.ACCOUNTING
    )
    runner = _runner(
        session_factory,
        settings,
        {Stage.CLASSIFY: _returning(Retry("model_unavailable", "connection refused", "fake"))},
    )
    message = _message(document_id, Stage.CLASSIFY, attempt=MAX_ATTEMPTS)
    assert await runner.process(Stage.CLASSIFY, message.to_json_bytes()) is Disposition.ACK

    document = await _document(session_factory, document_id)
    assert document.status is DocumentStatus.FAILED
    assert document.failed_stage is Stage.CLASSIFY
    assert (document.last_error_code, document.last_error) == (
        "model_unavailable",
        "connection refused",
    )
    [run] = await _runs(session_factory, document_id)
    assert (run.outcome, run.attempt, run.model) == (StageOutcome.FAILED, MAX_ATTEMPTS, "fake")
    event_row, dead_row = await _outbox(session_factory)
    event = DocumentEvent.model_validate(event_row.payload)
    assert (event.status, event.department) == (DocumentStatus.FAILED, Department.ACCOUNTING)
    assert (dead_row.exchange, dead_row.routing_key) == (DEAD_EXCHANGE, "stage.classify")
    assert dead_row.headers == {"x-error-code": "model_unavailable"}
    assert StageMessage.model_validate(dead_row.payload) == message


async def test_a_permanent_error_fails_at_once(
    session_factory: Factory, settings: Settings
) -> None:
    document_id = await _add_document(session_factory)
    runner = _runner(
        session_factory, settings, {Stage.TEXT: _returning(Fail("corrupt_file", "bad PDF"))}
    )
    message = _message(document_id, Stage.TEXT)
    assert await runner.process(Stage.TEXT, message.to_json_bytes()) is Disposition.ACK

    document = await _document(session_factory, document_id)
    assert (document.status, document.failed_stage) == (DocumentStatus.FAILED, Stage.TEXT)
    assert [row.exchange for row in await _outbox(session_factory)] == ["events", DEAD_EXCHANGE]


async def test_a_database_outage_requeues_the_delivery(settings: Settings) -> None:
    unreachable = settings.model_copy(update={"postgres_port": 1})
    engine = create_engine(unreachable)
    try:
        runner = _runner(
            create_session_factory(engine),
            settings,
            {Stage.TEXT: _returning(Advance(DocumentStatus.TEXT_READY))},
        )
        body = _message(uuid.uuid4(), Stage.TEXT).to_json_bytes()
        assert await runner.process(Stage.TEXT, body) is Disposition.REQUEUE
    finally:
        await engine.dispose()


# ------------------------------------------------------------------ manual retry


async def test_retry_document_resumes_from_the_failed_stage(session_factory: Factory) -> None:
    document_id = await _add_document(
        session_factory,
        status=DocumentStatus.FAILED,
        failed_stage=Stage.EXTRACT,
        last_error_code="model_timeout",
        department=Department.ACCOUNTING,
    )
    async with session_factory() as session, session.begin():
        started = await retry_document(session, document_id)

    assert (started.stage, started.status, started.version) == (
        Stage.EXTRACT,
        DocumentStatus.CLASSIFIED,
        2,
    )
    document = await _document(session_factory, document_id)
    assert (document.status, document.failed_stage) == (DocumentStatus.CLASSIFIED, None)
    assert document.last_error_code == "model_timeout"  # kept as history
    stage_row, event_row = await _outbox(session_factory)
    assert StageMessage.model_validate(stage_row.payload) == StageMessage(
        document_id=document_id,
        stage=Stage.EXTRACT,
        attempt=1,
        correlation_id=started.correlation_id,
        version=2,
    )
    event = DocumentEvent.model_validate(event_row.payload)
    assert (event.status, event.department) == (DocumentStatus.CLASSIFIED, Department.ACCOUNTING)


async def test_retry_document_refuses_a_document_that_is_not_failed(
    session_factory: Factory,
) -> None:
    document_id = await _add_document(session_factory, status=DocumentStatus.NEEDS_REVIEW)
    async with session_factory() as session:
        with pytest.raises(DocumentNotRetryableError) as raised:
            await retry_document(session, document_id)
        await session.rollback()
    assert raised.value.status is DocumentStatus.NEEDS_REVIEW
    assert raised.value.code == "document_not_retryable"
    with pytest.raises(DocumentNotFoundError):
        async with session_factory() as session:
            await retry_document(session, uuid.uuid4())
    assert await _outbox(session_factory) == []


# ----------------------------------------------------------------------- lookups


async def test_invoice_duplicates_compare_final_or_extracted_data(
    session_factory: Factory,
) -> None:
    invoice = {"number": "FV/7/2026", "seller": {"nip": "5260250274"}}
    current = await _add_document(session_factory, doc_type=DocType.INVOICE, extracted=invoice)
    earlier = await _add_document(
        session_factory,
        doc_type=DocType.INVOICE,
        status=DocumentStatus.APPROVED,
        extracted={"number": "other", "seller": {"nip": "5260250274"}},
        final=invoice,  # corrected by a person: `final` wins over `extracted`
    )
    await _add_document(  # rejected: not a duplicate
        session_factory,
        doc_type=DocType.INVOICE,
        status=DocumentStatus.REJECTED,
        extracted=invoice,
    )
    await _add_document(  # another seller
        session_factory,
        doc_type=DocType.INVOICE,
        extracted={"number": "FV/7/2026", "seller": {"nip": "1234563218"}},
    )
    lookups = DatabaseLookups(session_factory)

    found = await lookups.invoice_duplicates(
        seller_nip="5260250274", number="FV/7/2026", exclude=current
    )
    assert list(found) == [earlier]


async def test_the_handler_context_carries_the_message_and_lookups(
    session_factory: Factory, settings: Settings
) -> None:
    document_id = await _add_document(session_factory, status=DocumentStatus.EXTRACTED)
    seen: list[tuple[Stage, int, uuid.UUID, uuid.UUID]] = []

    async def handler(ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        seen.append((ctx.stage, ctx.attempt, ctx.correlation_id, document.id))
        duplicates = await ctx.lookups.invoice_duplicates(
            seller_nip="5260250274", number="X", exclude=document.id
        )
        return Advance(DocumentStatus.APPROVED if not duplicates else DocumentStatus.NEEDS_REVIEW)

    runner = _runner(session_factory, settings, {Stage.VALIDATE: handler})
    message = _message(document_id, Stage.VALIDATE, attempt=2)
    async with session_factory() as session, session.begin():
        await enqueue_stage(session, message)  # an unrelated row; the runner ignores it
    assert await runner.process(Stage.VALIDATE, message.to_json_bytes()) is Disposition.ACK
    assert seen == [(Stage.VALIDATE, 2, message.correlation_id, document_id)]
    assert (await _document(session_factory, document_id)).status is DocumentStatus.APPROVED


# ----------------------------------------------------------------------- versions


async def test_a_message_for_another_version_is_skipped(
    session_factory: Factory, settings: Settings
) -> None:
    document_id = await _add_document(session_factory, version=3)
    runner = _runner(
        session_factory, settings, {Stage.TEXT: _returning(Advance(DocumentStatus.TEXT_READY))}
    )
    for version in (2, 4):
        body = _message(document_id, Stage.TEXT, version=version).to_json_bytes()
        assert await runner.process(Stage.TEXT, body) is Disposition.ACK

    document = await _document(session_factory, document_id)
    assert (document.status, document.version) == (DocumentStatus.RECEIVED, 3)
    assert [run.outcome for run in await _runs(session_factory, document_id)] == [
        StageOutcome.SKIPPED,
        StageOutcome.SKIPPED,
    ]
    body = _message(document_id, Stage.TEXT, version=3).to_json_bytes()
    assert await runner.process(Stage.TEXT, body) is Disposition.ACK
    assert (await _document(session_factory, document_id)).version == 4
    [next_row] = [row for row in await _outbox(session_factory) if row.exchange == "pipeline"]
    assert StageMessage.model_validate(next_row.payload).version == 4


async def test_a_manual_retry_outdates_a_pending_retry_chain(
    session_factory: Factory, settings: Settings
) -> None:
    document_id = await _add_document(session_factory)
    runner = _runner(
        session_factory, settings, {Stage.TEXT: _returning(Retry("model_timeout", "slow"))}
    )
    first = _message(document_id, Stage.TEXT).to_json_bytes()
    assert await runner.process(Stage.TEXT, first) is Disposition.ACK
    [pending_row] = await _outbox(session_factory)
    pending = StageMessage.model_validate(pending_row.payload)
    assert (pending.attempt, pending.version) == (2, 2)
    # Meanwhile the document fails for another reason and a person retries it.
    async with session_factory() as session, session.begin():
        document = await session.get(Document, document_id)
        assert document is not None
        document.status = DocumentStatus.FAILED
        document.failed_stage = Stage.TEXT
        document.version = 3
    async with session_factory() as session, session.begin():
        resumed = await retry_document(session, document_id)
    assert resumed.version == 4

    assert await runner.process(Stage.TEXT, pending.to_json_bytes()) is Disposition.ACK
    assert (await _runs(session_factory, document_id))[-1].outcome is StageOutcome.SKIPPED
    assert (await _document(session_factory, document_id)).version == 4


# ------------------------------------------------------------ data the runner refuses


async def test_nul_characters_are_stripped_from_the_source_text(
    session_factory: Factory, settings: Settings
) -> None:
    document_id = await _add_document(session_factory)
    result = Advance(
        DocumentStatus.TEXT_READY,
        updates=DocumentUpdates(content_kind=ContentKind.TEXT, source_text="FV\x00/1"),
    )
    runner = _runner(session_factory, settings, {Stage.TEXT: _returning(result)})
    body = _message(document_id, Stage.TEXT).to_json_bytes()
    assert await runner.process(Stage.TEXT, body) is Disposition.ACK
    assert (await _document(session_factory, document_id)).source_text == "FV/1"


async def test_an_invalid_result_built_by_the_handler_ends_in_failed(
    session_factory: Factory, settings: Settings
) -> None:
    document_id = await _add_document(session_factory)

    async def handler(ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        bad: Any = {"amount": object()}  # not JSON: DocumentUpdates refuses it
        return Advance(DocumentStatus.TEXT_READY, updates=DocumentUpdates(extracted=bad))

    runner = _runner(session_factory, settings, {Stage.TEXT: handler})
    body = _message(document_id, Stage.TEXT, attempt=MAX_ATTEMPTS).to_json_bytes()
    assert await runner.process(Stage.TEXT, body) is Disposition.ACK
    document = await _document(session_factory, document_id)
    assert (document.status, document.last_error_code) == (
        DocumentStatus.FAILED,
        UNEXPECTED_ERROR,
    )


class _RefusingRunner(StageRunner):
    """Simulates the database refusing (or failing to store) every Advance."""

    def __init__(self, error: Exception, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.error = error

    async def _record_advance(self, run: Any, result: Advance) -> dict[str, Any]:
        raise self.error


def _unchecked(instance: Any, **values: Any) -> Any:
    """`instance` with `values` set behind its `__post_init__` checks: a handler bug the
    contract would normally catch, so what the database does with it can be tested."""
    for name, value in values.items():
        object.__setattr__(instance, name, value)
    return instance


def _refused_results() -> dict[str, Advance]:
    return {
        # The driver cannot encode a lone surrogate (UnicodeEncodeError behind a DBAPIError).
        "surrogate_in_source_text": Advance(
            DocumentStatus.TEXT_READY,
            updates=_unchecked(
                DocumentUpdates(content_kind=ContentKind.TEXT), source_text="ab\ud800cd"
            ),
        ),
        # JSON with a lone surrogate escape: PostgreSQL refuses it (SQLSTATE 22P02/22P05).
        "surrogate_in_finding_params": Advance(
            DocumentStatus.TEXT_READY,
            findings=(_unchecked(Finding(code="probe", passed=False), params={"v": "x\udcff"}),),
        ),
        # validation_results.field is VARCHAR(256): string_data_right_truncation (22001).
        "too_long_varchar": Advance(
            DocumentStatus.TEXT_READY,
            findings=(_unchecked(Finding(code="probe", passed=False), field="f" * 300),),
        ),
    }


@pytest.mark.parametrize("case", sorted(_refused_results()))
async def test_a_result_the_database_refuses_fails_the_document(
    session_factory: Factory, settings: Settings, case: str
) -> None:
    """Real refusals from PostgreSQL and asyncpg end in FAILED at once, never a requeue."""
    document_id = await _add_document(session_factory)
    runner = _runner(session_factory, settings, {Stage.TEXT: _returning(_refused_results()[case])})
    body = _message(document_id, Stage.TEXT).to_json_bytes()
    assert await runner.process(Stage.TEXT, body) is Disposition.ACK
    assert runner.requeue_pause() == 0.0

    document = await _document(session_factory, document_id)
    assert (document.status, document.failed_stage, document.last_error_code) == (
        DocumentStatus.FAILED,
        Stage.TEXT,
        INVALID_STAGE_RESULT,
    )
    assert document.source_text is None
    assert await _findings(session_factory, document_id) == []
    assert [run.outcome for run in await _runs(session_factory, document_id)] == [
        StageOutcome.FAILED
    ]
    assert [row.exchange for row in await _outbox(session_factory)] == ["events", DEAD_EXCHANGE]


async def test_an_unexpected_error_while_recording_fails_the_document(
    session_factory: Factory, settings: Settings
) -> None:
    """Not a connection problem: the same write would fail again, so no requeue loop."""
    document_id = await _add_document(session_factory)
    runner = _RefusingRunner(
        RuntimeError("a bug"),
        settings=settings,
        session_factory=session_factory,
        handlers={Stage.TEXT: _returning(Advance(DocumentStatus.TEXT_READY))},
        requeue_delay=0,
    )
    body = _message(document_id, Stage.TEXT).to_json_bytes()
    assert await runner.process(Stage.TEXT, body) is Disposition.ACK
    document = await _document(session_factory, document_id)
    assert (document.status, document.last_error_code) == (
        DocumentStatus.FAILED,
        INVALID_STAGE_RESULT,
    )


class _SqlState(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__(sqlstate)
        self.sqlstate = sqlstate


def _wrapped(orig: BaseException, kind: type[DBAPIError] = DBAPIError) -> DBAPIError:
    return kind("UPDATE documents ...", {}, orig)


def _chained(outer: Exception, inner: BaseException) -> Exception:
    outer.__cause__ = inner
    return outer


@pytest.mark.parametrize(
    ("error", "data", "connection"),
    [
        (_wrapped(_SqlState("22001")), True, False),  # value too long
        (_wrapped(_SqlState("22P02")), True, False),  # invalid JSON text
        (_wrapped(_SqlState("23505")), True, False),  # unique violation
        (
            _wrapped(_chained(Exception("enc"), UnicodeEncodeError("utf-8", "\ud800", 0, 1, "x"))),
            True,
            False,
        ),
        # asyncpg reports some refused arguments as an InterfaceError: still data.
        (_wrapped(_chained(Exception("arg"), ValueError("bad")), InterfaceError), True, False),
        (_wrapped(ConnectionRefusedError(), OperationalError), False, True),
        (_wrapped(ConnectionResetError()), False, True),
        (_wrapped(Exception("connection is closed"), InterfaceError), False, True),
        (_wrapped(_SqlState("57P01")), False, True),  # admin shutdown
        (_wrapped(_SqlState("40001")), False, True),  # serialization failure
        (TimeoutError(), False, True),
        (_wrapped(_SqlState("42703")), False, False),  # undefined column: a bug
        (RuntimeError("bug"), False, False),
    ],
)
def test_database_errors_are_classified_by_their_cause(
    error: Exception, data: bool, connection: bool
) -> None:
    assert (is_data_error(error), is_connection_error(error)) == (data, connection)


async def test_a_lost_database_connection_requeues_with_a_growing_pause(
    session_factory: Factory, settings: Settings
) -> None:
    document_id = await _add_document(session_factory)
    runner = _RefusingRunner(
        OperationalError("UPDATE documents ...", {}, ConnectionResetError()),
        settings=settings,
        session_factory=session_factory,
        handlers={Stage.TEXT: _returning(Advance(DocumentStatus.TEXT_READY))},
        requeue_delay=1.0,
        max_requeue_delay=3.0,
    )
    body = _message(document_id, Stage.TEXT).to_json_bytes()
    pauses = []
    for _ in range(4):
        assert await runner.process(Stage.TEXT, body) is Disposition.REQUEUE
        pauses.append(runner.requeue_pause())
    assert pauses == [1.0, 2.0, 3.0, 3.0]
    assert (await _document(session_factory, document_id)).status is DocumentStatus.RECEIVED


# ------------------------------------------------------- timeouts and concurrency


async def test_a_handler_that_runs_too_long_is_retried(
    session_factory: Factory, settings: Settings
) -> None:
    document_id = await _add_document(session_factory)

    async def handler(ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        await asyncio.sleep(30)
        return Advance(DocumentStatus.TEXT_READY)

    runner = StageRunner(
        settings=settings,
        session_factory=session_factory,
        handlers={Stage.TEXT: handler},
        stage_timeouts={Stage.TEXT: 0.2},
    )
    body = _message(document_id, Stage.TEXT).to_json_bytes()
    assert await asyncio.wait_for(runner.process(Stage.TEXT, body), 10) is Disposition.ACK
    assert (await _document(session_factory, document_id)).last_error_code == STAGE_TIMEOUT


async def test_model_stages_call_one_handler_at_a_time(
    session_factory: Factory, settings: Settings
) -> None:
    running = 0
    most = {Stage.CLASSIFY: 0, Stage.TEXT: 0}

    def handler_for(stage: Stage, status: DocumentStatus) -> StageHandler:
        async def handler(ctx: StageContext, document: DocumentSnapshot) -> StageResult:
            nonlocal running
            running += 1
            most[stage] = max(most[stage], running)
            await asyncio.sleep(0.2)
            running -= 1
            return Advance(status)

        return handler

    runner = _runner(
        session_factory,
        settings,
        {
            Stage.CLASSIFY: handler_for(Stage.CLASSIFY, DocumentStatus.CLASSIFIED),
            Stage.TEXT: handler_for(Stage.TEXT, DocumentStatus.TEXT_READY),
        },
    )
    for stage, status in (
        (Stage.CLASSIFY, DocumentStatus.TEXT_READY),
        (Stage.TEXT, DocumentStatus.RECEIVED),
    ):
        ids = [await _add_document(session_factory, status=status) for _ in range(3)]
        bodies = [_message(i, stage).to_json_bytes() for i in ids]
        await asyncio.gather(*(runner.process(stage, body) for body in bodies))
    assert most == {Stage.CLASSIFY: 1, Stage.TEXT: 3}


# ------------------------------------------------------------- reclassification


async def test_reclassify_resumes_at_extraction_with_fresh_data(
    session_factory: Factory,
) -> None:
    document_id = await _add_document(
        session_factory,
        status=DocumentStatus.NEEDS_REVIEW,
        doc_type=DocType.UNKNOWN,
        extracted={"old": True},
        final={"old": True},
        version=5,
    )
    async with session_factory() as session, session.begin():
        session.add_all(
            ValidationResult(document_id=document_id, stage=stage, code="old", passed=False)
            for stage in (Stage.TEXT, Stage.CLASSIFY, Stage.VALIDATE)
        )
    async with session_factory() as session, session.begin():
        resumed = await reclassify_document(
            session, document_id, DocType.INVOICE, Department.ACCOUNTING
        )

    assert (resumed.stage, resumed.status, resumed.version) == (
        Stage.EXTRACT,
        DocumentStatus.CLASSIFIED,
        6,
    )
    document = await _document(session_factory, document_id)
    assert (document.status, document.doc_type, document.department) == (
        DocumentStatus.CLASSIFIED,
        DocType.INVOICE,
        Department.ACCOUNTING,
    )
    assert (document.extracted, document.final) == (None, None)
    assert [row.stage for row in await _findings(session_factory, document_id)] == [Stage.TEXT]
    stage_row, _event_row = await _outbox(session_factory)
    queued = StageMessage.model_validate(stage_row.payload)
    assert (queued.stage, queued.version, queued.attempt) == (Stage.EXTRACT, 6, 1)

    async with session_factory() as session, session.begin():
        await session.execute(
            update(Document)
            .where(Document.id == document_id)
            .values(
                status=DocumentStatus.EXTRACTED,
                extracted={"number": "FV/7/2026", "seller": {"nip": "5260250274"}},
            )
        )
    duplicates = await DatabaseLookups(session_factory).invoice_duplicates(
        seller_nip="5260250274", number="FV/7/2026", exclude=uuid.uuid4()
    )
    assert list(duplicates) == [document_id]


async def test_reclassify_refuses_other_statuses_and_unknown(session_factory: Factory) -> None:
    document_id = await _add_document(session_factory, status=DocumentStatus.APPROVED)
    async with session_factory() as session:
        with pytest.raises(DocumentNotReclassifiableError):
            await reclassify_document(session, document_id, DocType.INVOICE, Department.ACCOUNTING)
        with pytest.raises(ValueError, match="unknown"):
            await reclassify_document(session, document_id, DocType.UNKNOWN, Department.ACCOUNTING)
        await session.rollback()
    assert await _outbox(session_factory) == []
