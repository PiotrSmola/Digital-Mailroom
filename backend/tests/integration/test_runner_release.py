"""A handler that gives a message up because the worker stops (`StageInterrupted`): the
runner records nothing and hands the message back to the queue at once."""

import uuid
from collections.abc import AsyncIterator
from datetime import date

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digital_mailroom.config import Settings
from digital_mailroom.db.models import Document, OutboxMessage, StageRun
from digital_mailroom.db.session import create_engine, create_session_factory
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.messaging.messages import StageMessage
from digital_mailroom.pipeline.contracts import (
    DocumentSnapshot,
    StageContext,
    StageInterrupted,
    StageResult,
)
from digital_mailroom.pipeline.runner import Disposition, StageRunner

Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
async def session_factory(migrated_database: Settings) -> AsyncIterator[Factory]:
    engine = create_engine(migrated_database)
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


class _Stopping:
    def __init__(self) -> None:
        self.stopped = False

    def begin_shutdown(self) -> None:
        self.stopped = True

    async def __call__(self, ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        raise StageInterrupted("the worker is stopping")


async def test_a_message_given_up_on_shutdown_is_released_and_nothing_is_written(
    session_factory: Factory, settings: Settings
) -> None:
    async with session_factory() as session, session.begin():
        document = Document(
            sha256=uuid.uuid4().hex * 2,
            original_filename="scan.jpg",
            stored_path="documents/00/x.jpg",
            content_type="image/jpeg",
            size_bytes=10,
            reference_date=date(2026, 11, 23),
        )
        session.add(document)
        await session.flush()
        document_id = document.id
    handler = _Stopping()
    runner = StageRunner(
        settings=settings,
        session_factory=session_factory,
        handlers={Stage.TEXT: handler},
        requeue_delay=60,  # a database requeue would wait; a release never does
    )
    runner.begin_shutdown()
    assert handler.stopped
    message = StageMessage(
        document_id=document_id,
        stage=Stage.TEXT,
        attempt=1,
        correlation_id=uuid.uuid4(),
        version=1,
    )
    assert await runner.process(Stage.TEXT, message.to_json_bytes()) is Disposition.RELEASE
    assert runner.requeue_pause() == 0  # not counted as a database error
    async with session_factory() as session:
        stored = await session.get(Document, document_id)
        assert stored is not None
        assert (stored.status, stored.version) == (DocumentStatus.RECEIVED, 1)
        runs = (await session.scalars(select(StageRun))).all()
        assert [run for run in runs if run.document_id == document_id] == []
        assert (await session.scalars(select(OutboxMessage))).all() == []
