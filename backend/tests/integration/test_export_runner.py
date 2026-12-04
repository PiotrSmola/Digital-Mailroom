"""The `export` stage in the stage runner, against the database (no broker).

The real `ExportStage` with an in-memory HTTP transport: the APPROVED transition queues
export (and creates the `exports` row), each attempt is counted in `exports` in the
runner's transaction, retries go to the retry exchanges with the same delivery id and
body, a refusal fails the document with `failed_stage=export`, and a manual retry
delivers the same delivery again. Also: the export file query on real rows.
"""

import copy
import hashlib
import hmac
import uuid
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_api_rest_support import invoice_input

from digital_mailroom.api.auth import CurrentUser
from digital_mailroom.config import Settings
from digital_mailroom.db.models import (
    Department,
    Document,
    Export,
    ExportStatus,
    OutboxMessage,
    StageRun,
    User,
    UserRole,
)
from digital_mailroom.db.session import create_engine, create_session_factory
from digital_mailroom.domain.document import ContentKind, DocType
from digital_mailroom.domain.status import DocumentStatus, Stage, StageOutcome
from digital_mailroom.export.data import load_approved_invoices
from digital_mailroom.export.schedule import (
    delivery_id_for,
    enqueue_export_after_approval,
    record_export_attempt,
)
from digital_mailroom.export.webhook import (
    WEBHOOK_BUSY,
    WEBHOOK_REJECTED,
    WEBHOOK_SERVER_ERROR,
    WEBHOOK_UNREACHABLE,
    WebhookSender,
)
from digital_mailroom.messaging.messages import StageMessage
from digital_mailroom.messaging.topology import DEAD_EXCHANGE, PIPELINE_EXCHANGE
from digital_mailroom.pipeline.actions import retry_document
from digital_mailroom.pipeline.contracts import (
    Advance,
    DocumentSnapshot,
    DocumentUpdates,
    StageContext,
    StageHandler,
    StageResult,
)
from digital_mailroom.pipeline.runner import (
    DatabaseLookups,
    Disposition,
    StageRunner,
    retry_exchange_after,
)
from digital_mailroom.pipeline.stages.export import ExportStage
from digital_mailroom.review.actions import approve, available_actions, validate
from digital_mailroom.review.codes import DocumentAction
from digital_mailroom.review.errors import DocumentNotReviewable

Factory = async_sessionmaker[AsyncSession]
SECRET = "test-webhook-secret-not-for-production-0123456789"  # noqa: S105

INVOICE: dict[str, Any] = {
    "number": "FV/2026/11/0153",
    "issue_date": "2026-11-18",
    "sale_date": "2026-11-18",
    "place_of_issue": "Poznań",
    "currency": "PLN",
    "seller": {
        "name": "Biuro Serwis Sp. z o.o.",
        "nip": "7792433421",
        "address_line1": "ul. Głogowska 12",
        "address_line2": "60-101 Poznań",
        "country_code": "PL",
    },
    "buyer": {
        "name": "Centrum Szkoleń Zawodowych Wektra",
        "nip": "5832741092",
        "address_line1": "ul. Wektorowa 12",
        "address_line2": "90-361 Łódź",
        "country_code": "PL",
    },
    "lines": [
        {
            "position": 1,
            "name": "Papier ksero A4, karton",
            "unit": "szt.",
            "quantity": "4",
            "unit_net_price": "112.50",
            "net_value": "450.00",
            "vat_rate": "23",
        }
    ],
    "rate_totals": [{"rate": "23", "net": "450.00", "vat": "103.50"}],
    "total_net": "450.00",
    "total_vat": "103.50",
    "total_gross": "553.50",
    "payment": {
        "due_date": "2026-12-02",
        "form": "6",
        "bank_account": "61109010140000071219812874",
        "paid": False,
        "payment_date": None,
    },
    "exemption_basis": None,
}


@pytest.fixture
async def factory(migrated_database: Settings) -> AsyncIterator[Factory]:
    engine = create_engine(migrated_database)
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


class Receiver:
    """A scripted receiver behind `httpx.MockTransport`; records every request."""

    def __init__(self, *answers: httpx.Response | Exception) -> None:
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def stage(self) -> ExportStage:
        sender = WebhookSender(
            url="http://receiver.test/api/invoices",
            secret=SECRET,
            timeout=5,
            transport=httpx.MockTransport(self),
        )
        return ExportStage(sender)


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


async def _add(factory: Factory, **values: Any) -> uuid.UUID:
    fields: dict[str, Any] = {
        "sha256": uuid.uuid4().hex * 2,
        "original_filename": "invoice.xml",
        "stored_path": "documents/00/x.xml",
        "content_type": "application/xml",
        "size_bytes": 10,
        "reference_date": date(2026, 11, 23),
        "content_kind": ContentKind.XML,
        "doc_type": DocType.INVOICE,
        "department": Department.ACCOUNTING,
        "status": DocumentStatus.EXTRACTED,
        "extracted": copy.deepcopy(INVOICE),
    }
    fields.update(values)
    async with factory() as session, session.begin():
        document = Document(**fields)
        session.add(document)
        await session.flush()
        return document.id


async def _document(factory: Factory, document_id: uuid.UUID) -> Document:
    async with factory() as session:
        document = await session.get(Document, document_id)
        assert document is not None
        return document


async def _export(factory: Factory, document_id: uuid.UUID) -> Export | None:
    async with factory() as session:
        return await session.scalar(select(Export).where(Export.document_id == document_id))


async def _outbox(factory: Factory) -> list[OutboxMessage]:
    async with factory() as session:
        return list(await session.scalars(select(OutboxMessage).order_by(OutboxMessage.id)))


async def _stage_rows(factory: Factory, stage: Stage) -> list[OutboxMessage]:
    return [
        row
        for row in await _outbox(factory)
        if row.routing_key == f"stage.{stage.value}" and row.exchange != DEAD_EXCHANGE
    ]


async def _runs(factory: Factory, document_id: uuid.UUID) -> list[StageRun]:
    async with factory() as session:
        statement = select(StageRun).where(StageRun.document_id == document_id)
        return list(await session.scalars(statement.order_by(StageRun.id)))


async def _approve(
    factory: Factory, settings: Settings, document_id: uuid.UUID, *, final: dict[str, Any] = INVOICE
) -> StageMessage:
    """Run `validate` to APPROVED; return the export message it queued."""
    result = Advance(DocumentStatus.APPROVED, updates=DocumentUpdates(final=copy.deepcopy(final)))
    runner = _runner(factory, settings, {Stage.VALIDATE: _returning(result)})
    message = StageMessage(
        document_id=document_id, stage=Stage.VALIDATE, correlation_id=uuid.uuid4(), version=1
    )
    assert await runner.process(Stage.VALIDATE, message.to_json_bytes()) is Disposition.ACK
    [row] = await _stage_rows(factory, Stage.EXPORT)
    return StageMessage.model_validate(row.payload)


def _signature(request: httpx.Request) -> str:
    signed = request.headers["x-mailroom-timestamp"].encode() + b"." + request.content
    return "sha256=" + hmac.new(SECRET.encode(), signed, hashlib.sha256).hexdigest()


# -------------------------------------------------------------- queueing the export


async def test_an_approved_invoice_is_queued_for_export(
    factory: Factory, migrated_database: Settings
) -> None:
    document_id = await _add(factory)
    message = await _approve(factory, migrated_database, document_id)

    assert (message.stage, message.attempt, message.version) == (Stage.EXPORT, 1, 2)
    [row] = await _stage_rows(factory, Stage.EXPORT)
    assert row.exchange == PIPELINE_EXCHANGE
    export = await _export(factory, document_id)
    assert export is not None
    assert export.status is ExportStatus.PENDING
    assert export.delivery_id == delivery_id_for(document_id)
    assert (export.attempts, export.http_status, export.delivered_at) == (0, None, None)
    assert (await _document(factory, document_id)).status is DocumentStatus.APPROVED


@pytest.mark.parametrize("doc_type", [DocType.TRAINEE_REQUEST, DocType.CUSTOMER_EMAIL])
async def test_other_types_stay_approved(
    factory: Factory, migrated_database: Settings, doc_type: DocType
) -> None:
    document_id = await _add(factory, doc_type=doc_type, extracted={"any": "data"})
    result = Advance(DocumentStatus.APPROVED)
    runner = _runner(factory, migrated_database, {Stage.VALIDATE: _returning(result)})
    message = StageMessage(
        document_id=document_id, stage=Stage.VALIDATE, correlation_id=uuid.uuid4(), version=1
    )
    assert await runner.process(Stage.VALIDATE, message.to_json_bytes()) is Disposition.ACK
    assert await _stage_rows(factory, Stage.EXPORT) == []
    assert await _export(factory, document_id) is None


async def test_an_approval_by_a_person_queues_export_in_its_transaction(factory: Factory) -> None:
    invoice = await _add(factory, status=DocumentStatus.APPROVED, version=3)
    email = await _add(factory, status=DocumentStatus.APPROVED, doc_type=DocType.CUSTOMER_EMAIL)
    correlation = uuid.uuid4()
    async with factory() as session, session.begin():
        queued = await enqueue_export_after_approval(
            session,
            document_id=invoice,
            doc_type=DocType.INVOICE,
            version=3,
            correlation_id=correlation,
        )
        not_queued = await enqueue_export_after_approval(
            session, document_id=email, doc_type=DocType.CUSTOMER_EMAIL, version=1
        )
    assert (queued, not_queued) == (True, False)
    [row] = await _stage_rows(factory, Stage.EXPORT)
    message = StageMessage.model_validate(row.payload)
    assert (message.document_id, message.version, message.correlation_id) == (
        invoice,
        3,
        correlation,
    )
    export = await _export(factory, invoice)
    assert export is not None and export.status is ExportStatus.PENDING
    assert await _export(factory, email) is None


async def test_a_rolled_back_approval_queues_nothing(factory: Factory) -> None:
    document_id = await _add(factory, status=DocumentStatus.APPROVED)
    with pytest.raises(RuntimeError):
        async with factory() as session, session.begin():
            await enqueue_export_after_approval(
                session, document_id=document_id, doc_type=DocType.INVOICE, version=1
            )
            raise RuntimeError("the approval failed")
    assert await _outbox(factory) == []
    assert await _export(factory, document_id) is None


# --------------------------------------------------------------------- delivering


async def test_a_delivery_exports_the_document(
    factory: Factory, migrated_database: Settings
) -> None:
    document_id = await _add(factory)
    message = await _approve(factory, migrated_database, document_id)
    receiver = Receiver(httpx.Response(201, json={"status": "accepted", "invoiceId": 7}))
    runner = _runner(factory, migrated_database, {Stage.EXPORT: receiver.stage()})

    assert await runner.process(Stage.EXPORT, message.to_json_bytes()) is Disposition.ACK

    document = await _document(factory, document_id)
    assert (document.status, document.version, document.failed_stage) == (
        DocumentStatus.EXPORTED,
        3,
        None,
    )
    export = await _export(factory, document_id)
    assert export is not None
    assert (export.status, export.http_status, export.attempts) == (ExportStatus.DELIVERED, 201, 1)
    assert export.delivered_at is not None and export.last_attempt_at == export.delivered_at
    assert export.last_error_code is None
    [request] = receiver.requests
    assert request.headers["x-mailroom-delivery"] == str(export.delivery_id)
    assert request.headers["x-mailroom-signature"] == _signature(request)
    runs = await _runs(factory, document_id)
    assert [(run.stage, run.outcome) for run in runs][-1] == (Stage.EXPORT, StageOutcome.OK)
    # EXPORTED is final: no stage message follows the one that queued export.
    assert len(await _stage_rows(factory, Stage.EXPORT)) == 1
    assert [row.routing_key for row in await _outbox(factory)][-1] == "document.status_changed"


async def test_retries_keep_the_delivery_and_the_body(
    factory: Factory, migrated_database: Settings
) -> None:
    document_id = await _add(factory)
    message = await _approve(factory, migrated_database, document_id)
    receiver = Receiver(
        httpx.Response(503, json={"code": "server_error"}),
        httpx.ConnectError("refused"),
        httpx.Response(429),
        httpx.Response(200, json={"status": "duplicate_delivery", "invoiceId": 7}),
    )
    runner = _runner(factory, migrated_database, {Stage.EXPORT: receiver.stage()})

    expected = [
        ("retry.5s", ExportStatus.RETRYING, 503, WEBHOOK_SERVER_ERROR),
        ("retry.30s", ExportStatus.RETRYING, None, WEBHOOK_UNREACHABLE),
        ("retry.120s", ExportStatus.RETRYING, 429, WEBHOOK_BUSY),
    ]
    for attempt, (exchange, status, http_status, code) in enumerate(expected, start=1):
        assert await runner.process(Stage.EXPORT, message.to_json_bytes()) is Disposition.ACK
        retried = (await _stage_rows(factory, Stage.EXPORT))[-1]
        assert retried.exchange == exchange
        message = StageMessage.model_validate(retried.payload)
        assert message.attempt == attempt + 1
        export = await _export(factory, document_id)
        assert export is not None
        assert (export.status, export.http_status, export.attempts) == (
            status,
            http_status,
            attempt,
        )
        assert export.last_error_code == code
        assert (await _document(factory, document_id)).status is DocumentStatus.APPROVED

    assert await runner.process(Stage.EXPORT, message.to_json_bytes()) is Disposition.ACK
    assert (await _document(factory, document_id)).status is DocumentStatus.EXPORTED
    export = await _export(factory, document_id)
    assert export is not None
    assert (export.status, export.http_status, export.attempts) == (ExportStatus.DELIVERED, 200, 4)
    assert export.last_error_code == WEBHOOK_BUSY  # kept as history

    deliveries = {request.headers["x-mailroom-delivery"] for request in receiver.requests}
    assert deliveries == {str(delivery_id_for(document_id))}
    assert len({request.content for request in receiver.requests}) == 1
    assert all(
        request.headers["x-mailroom-signature"] == _signature(request)
        for request in receiver.requests
    )
    outcomes = [
        (run.outcome, run.attempt)
        for run in await _runs(factory, document_id)
        if run.stage is Stage.EXPORT
    ]
    assert outcomes == [
        (StageOutcome.RETRY, 1),
        (StageOutcome.RETRY, 2),
        (StageOutcome.RETRY, 3),
        (StageOutcome.OK, 4),
    ]


async def test_a_refusal_fails_the_document_at_export(
    factory: Factory, migrated_database: Settings
) -> None:
    document_id = await _add(factory)
    message = await _approve(factory, migrated_database, document_id)
    receiver = Receiver(
        httpx.Response(422, json={"code": "invalid_payload", "details": {"errors": []}})
    )
    runner = _runner(factory, migrated_database, {Stage.EXPORT: receiver.stage()})

    assert await runner.process(Stage.EXPORT, message.to_json_bytes()) is Disposition.ACK

    document = await _document(factory, document_id)
    assert (document.status, document.failed_stage, document.last_error_code) == (
        DocumentStatus.FAILED,
        Stage.EXPORT,
        WEBHOOK_REJECTED,
    )
    assert document.last_error == "the receiver refused the invoice: HTTP 422 invalid_payload"
    export = await _export(factory, document_id)
    assert export is not None
    assert (export.status, export.http_status, export.attempts) == (ExportStatus.FAILED, 422, 1)
    assert export.delivered_at is None
    dead = [row for row in await _outbox(factory) if row.exchange == DEAD_EXCHANGE]
    assert [row.headers for row in dead] == [{"x-error-code": WEBHOOK_REJECTED}]
    assert len(receiver.requests) == 1


async def test_a_refused_invoice_can_be_corrected_and_sent_with_the_same_delivery_id(
    factory: Factory, migrated_database: Settings
) -> None:
    invoice = copy.deepcopy(INVOICE)
    invoice["seller"]["nip"] = "1111111112"
    document_id = await _add(factory, extracted=invoice)
    message = await _approve(factory, migrated_database, document_id, final=invoice)
    receiver = Receiver(
        httpx.Response(422, json={"code": "invalid_payload"}),
        httpx.Response(201, json={"status": "accepted", "invoiceId": 7}),
    )
    runner = _runner(factory, migrated_database, {Stage.EXPORT: receiver.stage()})
    assert await runner.process(Stage.EXPORT, message.to_json_bytes()) is Disposition.ACK
    failed = await _document(factory, document_id)

    async with factory() as session, session.begin():
        user = User(
            email="reviewer@example.com",
            password_hash="x",  # noqa: S106
            display_name="Reviewer",
            role=UserRole.ADMIN,
        )
        session.add(user)
        await session.flush()
        reviewer = CurrentUser.from_row(user)
        actions = available_actions(failed, reviewer)
        assert DocumentAction.APPROVE_WITH_CORRECTIONS in actions
        assert DocumentAction.APPROVE not in actions
        with pytest.raises(DocumentNotReviewable):
            await approve(session, reviewer, document_id)
        corrected_data = invoice_input(INVOICE)
        await validate(session, reviewer, document_id, corrected_data)
        outcome = await approve(
            session, reviewer, document_id, expected_version=failed.version, data=corrected_data
        )
    assert outcome.status is DocumentStatus.APPROVED
    corrected = await _document(factory, document_id)
    assert (corrected.failed_stage, corrected.final) == (None, INVOICE)

    queued = StageMessage.model_validate((await _stage_rows(factory, Stage.EXPORT))[-1].payload)
    assert queued.version == outcome.version
    assert await runner.process(Stage.EXPORT, queued.to_json_bytes()) is Disposition.ACK
    assert (await _document(factory, document_id)).status is DocumentStatus.EXPORTED
    export = await _export(factory, document_id)
    assert export is not None and (export.status, export.attempts) == (ExportStatus.DELIVERED, 2)
    first, second = receiver.requests
    assert first.headers["x-mailroom-delivery"] == second.headers["x-mailroom-delivery"]
    assert b"1111111112" in first.content and b"7792433421" in second.content


async def test_exhausted_retries_fail_the_document(
    factory: Factory, migrated_database: Settings
) -> None:
    document_id = await _add(factory)
    message = await _approve(factory, migrated_database, document_id)
    receiver = Receiver(*[httpx.Response(500) for _ in range(4)])
    runner = _runner(factory, migrated_database, {Stage.EXPORT: receiver.stage()})
    for _ in range(4):
        assert await runner.process(Stage.EXPORT, message.to_json_bytes()) is Disposition.ACK
        rows = await _stage_rows(factory, Stage.EXPORT)
        message = StageMessage.model_validate(rows[-1].payload)

    document = await _document(factory, document_id)
    assert (document.status, document.failed_stage, document.last_error_code) == (
        DocumentStatus.FAILED,
        Stage.EXPORT,
        WEBHOOK_SERVER_ERROR,
    )
    export = await _export(factory, document_id)
    assert export is not None
    assert (export.status, export.http_status, export.attempts) == (ExportStatus.FAILED, 500, 4)


async def test_a_manual_retry_sends_the_same_delivery_again(
    factory: Factory, migrated_database: Settings
) -> None:
    document_id = await _add(factory)
    message = await _approve(factory, migrated_database, document_id)
    receiver = Receiver(
        httpx.Response(401, json={"code": "signature_invalid"}),
        httpx.Response(200, json={"status": "duplicate_delivery", "invoiceId": 7}),
    )
    runner = _runner(factory, migrated_database, {Stage.EXPORT: receiver.stage()})
    assert await runner.process(Stage.EXPORT, message.to_json_bytes()) is Disposition.ACK
    assert (await _document(factory, document_id)).status is DocumentStatus.FAILED

    async with factory() as session, session.begin():
        resumed = await retry_document(session, document_id)
    assert (resumed.stage, resumed.status) == (Stage.EXPORT, DocumentStatus.APPROVED)
    retried = StageMessage.model_validate((await _stage_rows(factory, Stage.EXPORT))[-1].payload)
    assert await runner.process(Stage.EXPORT, retried.to_json_bytes()) is Disposition.ACK

    assert (await _document(factory, document_id)).status is DocumentStatus.EXPORTED
    export = await _export(factory, document_id)
    assert export is not None
    assert (export.status, export.attempts, export.http_status) == (ExportStatus.DELIVERED, 2, 200)
    first, second = receiver.requests
    assert first.headers["x-mailroom-delivery"] == second.headers["x-mailroom-delivery"]
    assert first.content == second.content


async def test_retry_after_lengthens_the_wait(
    factory: Factory, migrated_database: Settings
) -> None:
    document_id = await _add(factory)
    message = await _approve(factory, migrated_database, document_id)
    receiver = Receiver(httpx.Response(429, headers={"Retry-After": "60"}))
    runner = _runner(factory, migrated_database, {Stage.EXPORT: receiver.stage()})
    assert await runner.process(Stage.EXPORT, message.to_json_bytes()) is Disposition.ACK
    assert (await _stage_rows(factory, Stage.EXPORT))[-1].exchange == "retry.120s"


@pytest.mark.parametrize(
    ("attempt", "retry_after", "exchange"),
    [
        (1, None, "retry.5s"),
        (1, 5.0, "retry.5s"),
        (1, 6.0, "retry.30s"),
        (1, 60.0, "retry.120s"),
        (1, 3600.0, "retry.120s"),
        (2, 1.0, "retry.30s"),
        (3, 31.0, "retry.120s"),
        (4, 1.0, None),
        (4, None, None),
    ],
)
def test_retry_exchange_after(
    attempt: int, retry_after: float | None, exchange: str | None
) -> None:
    assert retry_exchange_after(attempt, retry_after) == exchange


async def test_a_stale_export_message_sends_nothing(
    factory: Factory, migrated_database: Settings
) -> None:
    document_id = await _add(factory)
    message = await _approve(factory, migrated_database, document_id)
    accepted = {"status": "accepted", "invoiceId": 7}
    receiver = Receiver(httpx.Response(201, json=accepted), httpx.Response(201, json=accepted))
    runner = _runner(factory, migrated_database, {Stage.EXPORT: receiver.stage()})
    assert await runner.process(Stage.EXPORT, message.to_json_bytes()) is Disposition.ACK
    # A duplicate of the delivered message: the document is EXPORTED, the run is skipped.
    assert await runner.process(Stage.EXPORT, message.to_json_bytes()) is Disposition.ACK
    assert len(receiver.requests) == 1
    export = await _export(factory, document_id)
    assert export is not None and export.attempts == 1


# ------------------------------------------------------------------------ lookups


async def test_approval_time_and_reviewer(factory: Factory, migrated_database: Settings) -> None:
    lookups = DatabaseLookups(factory)
    automatic = await _add(factory)
    await _approve(factory, migrated_database, automatic)
    [validation] = await _runs(factory, automatic)
    approval = await lookups.approval(automatic)
    assert (approval.approved_at, approval.approved_by) == (validation.finished_at, None)

    async with factory() as session, session.begin():
        user = User(
            email="anna.nowak@wektra.example",
            password_hash="x",  # noqa: S106
            role=UserRole.REVIEWER,
            department=Department.ACCOUNTING,
            display_name="Anna Nowak",
        )
        session.add(user)
        await session.flush()
        reviewed_at = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
        by_person = Document(
            sha256=uuid.uuid4().hex * 2,
            original_filename="scan.jpg",
            stored_path="documents/00/y.jpg",
            content_type="image/jpeg",
            size_bytes=1,
            reference_date=date(2026, 11, 20),
            doc_type=DocType.INVOICE,
            status=DocumentStatus.APPROVED,
            final=copy.deepcopy(INVOICE),
            reviewer_id=user.id,
            reviewed_at=reviewed_at,
        )
        session.add(by_person)
        await session.flush()
        person_id = by_person.id
    approval = await lookups.approval(person_id)
    assert (approval.approved_at, approval.approved_by) == (
        reviewed_at,
        "anna.nowak@wektra.example",
    )

    with pytest.raises(LookupError):
        await lookups.approval(uuid.uuid4())


# --------------------------------------------------------------------- the table


async def test_record_export_attempt_creates_a_missing_row(factory: Factory) -> None:
    document_id = await _add(factory, status=DocumentStatus.APPROVED)
    at = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
    async with factory() as session, session.begin():
        await record_export_attempt(
            session,
            document_id=document_id,
            status=ExportStatus.RETRYING,
            at=at,
            error_code="webhook_timeout",
            error_message="no answer\x00",
        )
    export = await _export(factory, document_id)
    assert export is not None
    assert (export.attempts, export.status, export.last_attempt_at, export.last_error) == (
        1,
        ExportStatus.RETRYING,
        at,
        "no answer",
    )
    with pytest.raises(ValueError, match="pending"):
        async with factory() as session, session.begin():
            await record_export_attempt(
                session, document_id=document_id, status=ExportStatus.PENDING, at=at
            )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE exports SET status = 'delivered'",  # without delivered_at
        "UPDATE exports SET delivered_at = now()",  # not delivered
        "UPDATE exports SET http_status = 600",
        "UPDATE exports SET attempts = -1",
        "UPDATE exports SET status = 'sent'",
    ],
)
async def test_the_table_refuses_inconsistent_rows(factory: Factory, statement: str) -> None:
    document_id = await _add(factory, status=DocumentStatus.APPROVED)
    async with factory() as session, session.begin():
        await enqueue_export_after_approval(
            session, document_id=document_id, doc_type=DocType.INVOICE, version=1
        )
    with pytest.raises(IntegrityError):
        async with factory() as session, session.begin():
            await session.execute(text(statement))


async def test_one_row_per_document_and_per_delivery(factory: Factory) -> None:
    document_id = await _add(factory, status=DocumentStatus.APPROVED)
    for _ in range(2):
        async with factory() as session, session.begin():
            await enqueue_export_after_approval(
                session, document_id=document_id, doc_type=DocType.INVOICE, version=1
            )
    async with factory() as session:
        rows = list(await session.scalars(select(Export)))
    assert len(rows) == 1
    with pytest.raises(IntegrityError):
        async with factory() as session, session.begin():
            other = await _add(factory, status=DocumentStatus.APPROVED)
            session.add(Export(document_id=other, delivery_id=rows[0].delivery_id))


async def test_deleting_a_document_deletes_its_export(factory: Factory) -> None:
    document_id = await _add(factory, status=DocumentStatus.APPROVED)
    async with factory() as session, session.begin():
        await enqueue_export_after_approval(
            session, document_id=document_id, doc_type=DocType.INVOICE, version=1
        )
    async with factory() as session, session.begin():
        await session.execute(text("DELETE FROM documents WHERE id = :id"), {"id": document_id})
    assert await _export(factory, document_id) is None


async def test_migration_downgrade_and_upgrade(
    migrated_database: Settings, factory: Factory, alembic: Any
) -> None:
    # Select the export branch explicitly because the merge revision has two parents.
    down = alembic(migrated_database, "downgrade", "0003_trainees")
    assert down.returncode == 0, down.stderr
    async with factory() as session:
        assert await session.scalar(text("SELECT to_regclass('public.exports')")) is None
        assert await session.scalar(text("SELECT to_regclass('public.login_failures')")) is not None
    up = alembic(migrated_database, "upgrade", "head")
    assert up.returncode == 0, up.stderr
    async with factory() as session:
        assert await session.scalar(text("SELECT to_regclass('public.exports')")) is not None


# ------------------------------------------------------------- the export files


async def test_load_approved_invoices(factory: Factory) -> None:
    def data(number: str, issued: str) -> dict[str, Any]:
        return {
            **copy.deepcopy(INVOICE),
            "number": number,
            "issue_date": issued,
            "sale_date": issued,
        }

    approved = await _add(
        factory,
        status=DocumentStatus.APPROVED,
        final=data("A/1", "2026-02-10"),
        reference_date=date(2026, 3, 1),
        created_at=datetime(2026, 3, 1, 1, tzinfo=UTC),
    )
    exported = await _add(
        factory,
        status=DocumentStatus.EXPORTED,
        final=data("B/1", "2026-02-01"),
        reference_date=date(2026, 3, 1),
        created_at=datetime(2026, 2, 28, 23, 30, tzinfo=UTC),
    )
    from_extracted = await _add(
        factory,
        status=DocumentStatus.APPROVED,
        final=None,
        extracted=data("C/1", "2026-03-10"),
        reference_date=date(2026, 3, 31),
        created_at=datetime(2026, 3, 31, 8, tzinfo=UTC),
    )
    corrected = await _add(
        factory,
        status=DocumentStatus.APPROVED,
        extracted=data("D/OLD", "2026-02-01"),
        final=data("D/1", "2026-03-15"),
        reference_date=date(2026, 3, 15),
        created_at=datetime(2026, 3, 15, 8, tzinfo=UTC),
    )
    await _add(
        factory,
        status=DocumentStatus.NEEDS_REVIEW,
        extracted=data("E/1", "2026-03-11"),
        reference_date=date(2026, 3, 12),
    )
    await _add(
        factory,
        status=DocumentStatus.REJECTED,
        extracted=data("F/1", "2026-03-11"),
        reference_date=date(2026, 3, 12),
    )
    await _add(
        factory,
        status=DocumentStatus.APPROVED,
        final=data("G/1", "2026-03-15"),
        reference_date=date(2026, 4, 1),
    )
    await _add(
        factory,
        status=DocumentStatus.APPROVED,
        final=data("H/1", "2026-02-28"),
        reference_date=date(2026, 2, 28),
    )
    await _add(
        factory,
        status=DocumentStatus.APPROVED,
        doc_type=DocType.CUSTOMER_EMAIL,
        final={"issue_date": "2026-03-12"},
        reference_date=date(2026, 3, 12),
    )
    broken = await _add(
        factory,
        status=DocumentStatus.APPROVED,
        final={"issue_date": "2026-03-20", "number": "X"},
        reference_date=date(2026, 3, 20),
    )

    async with factory() as session:
        export = await load_approved_invoices(
            session, date_from=date(2026, 3, 1), date_to=date(2026, 3, 31)
        )
    assert [(item.document_id, item.invoice.number) for item in export.invoices] == [
        (exported, "B/1"),
        (approved, "A/1"),
        (corrected, "D/1"),
        (from_extracted, "C/1"),
    ]
    assert export.skipped == (broken,)
    assert export.invoices[0].received_date == date(2026, 3, 1)
    assert (export.date_from, export.date_to) == (date(2026, 3, 1), date(2026, 3, 31))
