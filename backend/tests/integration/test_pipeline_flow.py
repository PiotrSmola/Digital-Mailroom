"""The pipeline end to end on the test broker: outbox relay, stage consumers, stub handlers.

Retries normally wait 5, 30 and 120 s in the `retry.*` queues. The fast tests move
messages out of those queues at once (as if the TTL had expired), which exercises the
same path; one slow test waits for the real 5 s TTL.
"""

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator, Callable, Mapping
from datetime import date
from typing import Any

import aio_pika
import pytest
from aio_pika.abc import AbstractIncomingMessage, AbstractRobustConnection
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digital_mailroom.config import Settings
from digital_mailroom.db.models import Department, Document, OutboxMessage, StageRun
from digital_mailroom.db.session import create_engine, create_session_factory
from digital_mailroom.domain.document import ContentKind, DocType
from digital_mailroom.domain.status import DocumentStatus, Stage, StageOutcome
from digital_mailroom.messaging.connection import BrokerConnection
from digital_mailroom.messaging.messages import StageMessage, parse_stage_message
from digital_mailroom.messaging.outbox import enqueue_stage
from digital_mailroom.messaging.relay import OutboxRelay
from digital_mailroom.messaging.topology import (
    DEAD_QUEUE,
    MAX_ATTEMPTS,
    PIPELINE_EXCHANGE,
    RETRY_DELAYS_SECONDS,
    declare_topology,
    retry_queue,
    stage_queue,
)
from digital_mailroom.pipeline.actions import retry_document
from digital_mailroom.pipeline.contracts import (
    UNEXPECTED_ERROR,
    Advance,
    DocumentSnapshot,
    DocumentUpdates,
    Finding,
    StageContext,
    StageHandler,
    StageResult,
)
from digital_mailroom.pipeline.runner import StageRunner
from digital_mailroom.pipeline.worker import StageConsumer

Factory = async_sessionmaker[AsyncSession]
PIPELINE_STAGES = (Stage.TEXT, Stage.CLASSIFY, Stage.EXTRACT, Stage.VALIDATE)


@pytest.fixture
async def session_factory(migrated_database: Settings) -> AsyncIterator[Factory]:
    engine = create_engine(migrated_database)
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


@pytest.fixture
async def amqp(settings: Settings) -> AsyncIterator[AbstractRobustConnection]:
    """A plain connection for the test itself; every pipeline queue starts empty."""
    connection = await aio_pika.connect_robust(settings.rabbitmq_url, timeout=10)
    channel = await connection.channel()
    topology = await declare_topology(channel)
    names = [stage_queue(stage) for stage in Stage]
    names += [retry_queue(delay) for delay in RETRY_DELAYS_SECONDS] + [DEAD_QUEUE]
    for name in names:
        await topology.queues[name].purge()
    await channel.close()
    try:
        yield connection
    finally:
        await connection.close()


@pytest.fixture
async def broker(settings: Settings) -> AsyncIterator[BrokerConnection]:
    connection = BrokerConnection(settings.rabbitmq_url, reconnect_interval=0.2)
    connection.start()
    try:
        yield connection
    finally:
        await connection.close()


def _stub_handlers() -> dict[Stage, StageHandler]:
    async def text(ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        updates = DocumentUpdates(content_kind=ContentKind.XML, source_text="FV/1/2026")
        return Advance(DocumentStatus.TEXT_READY, updates=updates)

    async def classify(ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        updates = DocumentUpdates(doc_type=DocType.INVOICE, department=Department.ACCOUNTING)
        return Advance(DocumentStatus.CLASSIFIED, updates=updates, model="fake")

    async def extract(ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        invoice = {"number": "FV/1/2026", "seller": {"nip": "5260250274"}}
        return Advance(
            DocumentStatus.EXTRACTED, updates=DocumentUpdates(extracted=invoice), model="fake"
        )

    async def validate(ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        assert document.extracted is not None
        duplicates = await ctx.lookups.invoice_duplicates(
            seller_nip="5260250274", number="FV/1/2026", exclude=document.id
        )
        return Advance(
            DocumentStatus.NEEDS_REVIEW if duplicates else DocumentStatus.APPROVED,
            updates=DocumentUpdates(final=document.extracted),
            findings=(Finding(code="totals", passed=True),),
        )

    return {
        Stage.TEXT: text,
        Stage.CLASSIFY: classify,
        Stage.EXTRACT: extract,
        Stage.VALIDATE: validate,
    }


class Pipeline:
    """A relay and one consumer for every stage, running in this event loop."""

    def __init__(
        self,
        settings: Settings,
        factory: Factory,
        broker: BrokerConnection,
        handlers: Mapping[Stage, StageHandler],
    ) -> None:
        self.runner = StageRunner(
            settings=settings, session_factory=factory, handlers=handlers, requeue_delay=0.1
        )
        self.consumer = StageConsumer(broker, self.runner, PIPELINE_STAGES, concurrency=4)
        self.relay = OutboxRelay(factory, broker, idle_interval=0.05, max_idle_interval=0.2)
        self._stop = asyncio.Event()
        self._relay_task: asyncio.Task[None] | None = None

    async def __aenter__(self) -> "Pipeline":
        await asyncio.wait_for(self.consumer.start(), timeout=10)
        self._relay_task = asyncio.create_task(self.relay.run(self._stop))
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        self._stop.set()
        if self._relay_task is not None:
            await asyncio.wait_for(self._relay_task, timeout=10)
        await asyncio.wait_for(self.consumer.stop(), timeout=10)


@contextlib.asynccontextmanager
async def _expire_retries_at_once(connection: AbstractRobustConnection) -> AsyncIterator[None]:
    """Move messages from the retry queues back to `pipeline` at once (TTL "expired")."""
    channel = await connection.channel()
    topology = await declare_topology(channel)
    queues = [topology.queues[retry_queue(delay)] for delay in RETRY_DELAYS_SECONDS]
    pipeline = topology.exchanges[PIPELINE_EXCHANGE]

    async def loop() -> None:
        while True:
            for queue in queues:
                message = await queue.get(no_ack=False, fail=False)
                if message is not None:
                    await pipeline.publish(
                        aio_pika.Message(message.body, content_type=message.content_type),
                        routing_key=message.routing_key or "",
                    )
                    await message.ack()
            await asyncio.sleep(0.05)

    task = asyncio.create_task(loop())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await channel.close()


async def _add_received_document(factory: Factory, **values: Any) -> StageMessage:
    """What intake does: a RECEIVED document and its first stage message, one commit."""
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
        message = StageMessage(
            document_id=document.id, stage=Stage.TEXT, correlation_id=uuid.uuid4(), version=1
        )
        await enqueue_stage(session, message)
    return message


async def _wait_for(
    factory: Factory,
    document_id: uuid.UUID,
    done: Callable[[Document], bool],
    *,
    within: float = 20,
) -> Document:
    deadline = asyncio.get_running_loop().time() + within
    while True:
        async with factory() as session:
            document = await session.get(Document, document_id)
        assert document is not None
        if done(document):
            return document
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"document still {document.status} after {within} s")
        await asyncio.sleep(0.1)


async def _runs(factory: Factory, document_id: uuid.UUID) -> list[tuple[Stage, StageOutcome]]:
    async with factory() as session:
        rows = await session.scalars(
            select(StageRun).where(StageRun.document_id == document_id).order_by(StageRun.id)
        )
        return [(run.stage, run.outcome) for run in rows]


async def _until_published(factory: Factory, within: float = 10) -> None:
    deadline = asyncio.get_running_loop().time() + within
    while True:
        async with factory() as session:
            pending = await session.scalar(
                select(OutboxMessage.id).where(OutboxMessage.published_at.is_(None)).limit(1)
            )
        if pending is None:
            return
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("the outbox was not drained")
        await asyncio.sleep(0.1)


async def _dead_messages(connection: AbstractRobustConnection) -> list[AbstractIncomingMessage]:
    channel = await connection.channel()
    queue = await channel.declare_queue(DEAD_QUEUE, passive=True)
    found: list[AbstractIncomingMessage] = []
    while (message := await queue.get(no_ack=True, fail=False)) is not None:
        found.append(message)
    await channel.close()
    return found


# ---------------------------------------------------------------------------- tests


async def test_a_document_goes_through_every_stage_to_approved(
    settings: Settings,
    session_factory: Factory,
    broker: BrokerConnection,
    amqp: AbstractRobustConnection,
) -> None:
    message = await _add_received_document(session_factory)
    async with Pipeline(settings, session_factory, broker, _stub_handlers()):
        document = await _wait_for(
            session_factory,
            message.document_id,
            lambda d: d.status is DocumentStatus.APPROVED,
        )
        await _until_published(session_factory)

    assert document.version == 5
    assert (document.doc_type, document.department) == (DocType.INVOICE, Department.ACCOUNTING)
    assert document.final == {"number": "FV/1/2026", "seller": {"nip": "5260250274"}}
    assert await _runs(session_factory, message.document_id) == [
        (stage, StageOutcome.OK) for stage in PIPELINE_STAGES
    ]


async def test_a_duplicate_delivery_changes_nothing(
    settings: Settings,
    session_factory: Factory,
    broker: BrokerConnection,
    amqp: AbstractRobustConnection,
) -> None:
    message = await _add_received_document(session_factory)
    async with session_factory() as session, session.begin():
        await enqueue_stage(session, message)  # the same message published twice
    async with Pipeline(settings, session_factory, broker, _stub_handlers()):
        await _wait_for(
            session_factory, message.document_id, lambda d: d.status is DocumentStatus.APPROVED
        )
        await _until_published(session_factory)
        await asyncio.sleep(0.5)  # let a straggler arrive, if there were one

    async with session_factory() as session:
        document = await session.get(Document, message.document_id)
    assert document is not None
    assert document.version == 5
    runs = await _runs(session_factory, message.document_id)
    # The second copy is either skipped (it came after the first committed) or its
    # result discarded by the guarded update (both ran at once): never a second OK.
    assert runs.count((Stage.TEXT, StageOutcome.OK)) == 1
    assert set(runs) - {(Stage.TEXT, StageOutcome.SKIPPED)} == {
        (stage, StageOutcome.OK) for stage in PIPELINE_STAGES
    }
    assert [run for run in runs if run[0] is not Stage.TEXT] == [
        (stage, StageOutcome.OK) for stage in PIPELINE_STAGES[1:]
    ]


async def test_a_failing_stage_is_retried_then_failed_and_resumed_by_hand(
    settings: Settings,
    session_factory: Factory,
    broker: BrokerConnection,
    amqp: AbstractRobustConnection,
) -> None:
    handlers = _stub_handlers()
    working_extract = handlers[Stage.EXTRACT]
    broken = True

    async def extract(ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        if broken:
            raise ConnectionError("model server not reachable")
        return await working_extract(ctx, document)

    handlers[Stage.EXTRACT] = extract
    message = await _add_received_document(session_factory)
    async with (
        _expire_retries_at_once(amqp),
        Pipeline(settings, session_factory, broker, handlers),
    ):
        failed = await _wait_for(
            session_factory, message.document_id, lambda d: d.status is DocumentStatus.FAILED
        )
        await _until_published(session_factory)
        await asyncio.sleep(0.3)
        dead = [
            m
            for m in await _dead_messages(amqp)
            if parse_stage_message(m.body).document_id == message.document_id
        ]

        broken = False
        async with session_factory() as session, session.begin():
            resumed = await retry_document(session, message.document_id)
        approved = await _wait_for(
            session_factory, message.document_id, lambda d: d.status is DocumentStatus.APPROVED
        )

    assert (failed.failed_stage, failed.last_error_code) == (Stage.EXTRACT, UNEXPECTED_ERROR)
    assert [parse_stage_message(m.body).attempt for m in dead] == [MAX_ATTEMPTS]
    assert dead[0].headers == {"x-error-code": UNEXPECTED_ERROR}
    assert resumed.stage is Stage.EXTRACT
    assert approved.failed_stage is None
    extract_runs = [
        outcome
        for stage, outcome in await _runs(session_factory, message.document_id)
        if stage is Stage.EXTRACT
    ]
    assert extract_runs == [StageOutcome.RETRY] * (MAX_ATTEMPTS - 1) + [
        StageOutcome.FAILED,
        StageOutcome.OK,
    ]


@pytest.mark.slow
async def test_a_retry_waits_in_the_retry_queue_and_comes_back(
    settings: Settings,
    session_factory: Factory,
    broker: BrokerConnection,
    amqp: AbstractRobustConnection,
) -> None:
    handlers = _stub_handlers()
    working_text = handlers[Stage.TEXT]
    calls: list[float] = []

    async def text(ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        calls.append(asyncio.get_running_loop().time())
        if len(calls) == 1:
            raise TimeoutError("first try times out")
        return await working_text(ctx, document)

    handlers[Stage.TEXT] = text
    message = await _add_received_document(session_factory)
    async with Pipeline(settings, session_factory, broker, handlers):
        await _wait_for(
            session_factory,
            message.document_id,
            lambda d: d.status is DocumentStatus.APPROVED,
            within=30,
        )

    assert len(calls) == 2
    assert calls[1] - calls[0] >= RETRY_DELAYS_SECONDS[0] - 0.5


async def test_the_worker_finishes_the_message_in_progress_when_stopped(
    settings: Settings,
    session_factory: Factory,
    broker: BrokerConnection,
    amqp: AbstractRobustConnection,
) -> None:
    handlers = _stub_handlers()
    started = asyncio.Event()
    working_text = handlers[Stage.TEXT]

    async def text(ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        started.set()
        await asyncio.sleep(0.5)
        return await working_text(ctx, document)

    message = await _add_received_document(session_factory)
    pipeline = Pipeline(settings, session_factory, broker, {**handlers, Stage.TEXT: text})
    async with pipeline:
        await asyncio.wait_for(started.wait(), timeout=10)
        await asyncio.wait_for(pipeline.consumer.stop(), timeout=10)  # mid-handler

    async with session_factory() as session:
        document = await session.get(Document, message.document_id)
    assert document is not None
    assert document.status is DocumentStatus.TEXT_READY
    assert await _runs(session_factory, message.document_id) == [(Stage.TEXT, StageOutcome.OK)]
