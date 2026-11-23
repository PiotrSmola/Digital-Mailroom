"""The pipeline tables (migration 0002) and the outbox write helpers."""

import uuid
from collections.abc import Callable
from datetime import date
from subprocess import CompletedProcess

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from digital_mailroom.config import Settings
from digital_mailroom.db.models import Document, OutboxMessage
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.messaging.messages import (
    DocumentEvent,
    DocumentEventType,
    StageMessage,
    utc_now,
)
from digital_mailroom.messaging.outbox import enqueue, enqueue_event, enqueue_stage

Alembic = Callable[..., CompletedProcess[str]]


def _document(**overrides: object) -> Document:
    values: dict[str, object] = {
        "sha256": uuid.uuid4().hex * 2,
        "original_filename": "invoice.xml",
        "stored_path": "documents/00/x.xml",
        "content_type": "application/xml",
        "size_bytes": 10,
        "reference_date": date(2026, 11, 23),
    }
    values.update(overrides)
    return Document(**values)


async def test_intake_writes_a_document_and_its_messages_in_one_transaction(
    db_session: AsyncSession,
) -> None:
    async with db_session.begin():
        document = _document()
        db_session.add(document)
        await db_session.flush()
        message = StageMessage(
            version=1, document_id=document.id, stage=Stage.TEXT, correlation_id=uuid.uuid4()
        )
        stage_row = await enqueue_stage(db_session, message)
        event = DocumentEvent(
            type=DocumentEventType.CREATED,
            document_id=document.id,
            status=DocumentStatus.RECEIVED,
            at=utc_now(),
        )
        event_row = await enqueue_event(db_session, event)

    assert document.status is DocumentStatus.RECEIVED
    assert document.version == 1
    assert stage_row.id < event_row.id
    rows = (await db_session.scalars(select(OutboxMessage).order_by(OutboxMessage.id))).all()
    assert [(r.exchange, r.routing_key, r.published_at) for r in rows] == [
        ("pipeline", "stage.text", None),
        ("events", "document.created", None),
    ]
    assert StageMessage.model_validate(rows[0].payload) == message
    assert rows[0].headers == {}


async def test_enqueue_refuses_unknown_exchanges(db_session: AsyncSession) -> None:
    with pytest.raises(ValueError, match="unknown exchange"):
        await enqueue(db_session, exchange="pipline", routing_key="stage.text", payload={})


async def test_failed_stage_is_set_exactly_when_failed(db_session: AsyncSession) -> None:
    db_session.add(_document(status=DocumentStatus.FAILED))
    with pytest.raises(IntegrityError, match="ck_documents_failed_stage_iff_failed"):
        await db_session.flush()
    await db_session.rollback()

    db_session.add(_document(status=DocumentStatus.FAILED, failed_stage=Stage.EXTRACT))
    await db_session.commit()


async def test_unpublished_outbox_rows_use_the_partial_index(db_session: AsyncSession) -> None:
    await db_session.execute(text("SET enable_seqscan = off"))
    plan = (
        await db_session.execute(
            text("EXPLAIN SELECT id FROM outbox WHERE published_at IS NULL ORDER BY id LIMIT 10")
        )
    ).scalars()

    assert "ix_outbox_unpublished" in "\n".join(plan)


async def test_downgrade_to_0001_and_back_to_head(
    migrated_database: Settings, alembic: Alembic
) -> None:
    down = alembic(migrated_database, "downgrade", "0001")
    assert down.returncode == 0, down.stderr
    up = alembic(migrated_database, "upgrade", "head")
    assert up.returncode == 0, up.stderr
