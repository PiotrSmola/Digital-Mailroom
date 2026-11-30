"""Queue documents for the `export` stage and record its delivery attempts (`exports`).

Both helpers work inside the caller's transaction, like `messaging.outbox`: they never
commit and never open a session of their own.

- `enqueue_export`: every writer of an APPROVED status for an exportable type calls it in
  the transaction that writes the status: the stage runner after `validate`, and the
  review action "approve" (stage 4) through `enqueue_export_after_approval`. It creates
  the `exports` row (`pending`) and puts the `export` stage message into the outbox.
- `record_export_attempt`: the stage runner calls it in the transaction that records an
  `export` run (delivered, retrying or failed), so the row always agrees with the
  document's status and its `stage_runs`.

The delivery id (`X-Mailroom-Delivery`) is derived from the document id
(`delivery_id_for`), so it is the same for every attempt, whoever schedules it, and even
if the `exports` row were lost: the receiver never books one document twice.
"""

import uuid
from datetime import datetime
from typing import Final

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from digital_mailroom.db.models import CODE_LENGTH, Export, ExportStatus
from digital_mailroom.domain.document import DocType
from digital_mailroom.domain.status import Stage
from digital_mailroom.export import has_exporter
from digital_mailroom.messaging.messages import StageMessage
from digital_mailroom.messaging.outbox import enqueue_stage

# Namespace of the delivery ids (UUIDv5 of the document id). Never change it: a changed
# namespace gives every document a new delivery id, and the receiver would accept an
# invoice it already booked as a new one.
DELIVERY_NAMESPACE: Final = uuid.UUID("2f1d7c3e-6a51-4c8e-9b0d-6d1f0e7a4b52")
MAX_ERROR_LENGTH: Final = 2000


def delivery_id_for(document_id: uuid.UUID) -> uuid.UUID:
    """The webhook delivery id of a document: stable across every attempt."""
    return uuid.uuid5(DELIVERY_NAMESPACE, str(document_id))


async def enqueue_export(
    session: AsyncSession, *, document_id: uuid.UUID, correlation_id: uuid.UUID, version: int
) -> None:
    """Queue `export` for an APPROVED document whose type has an exporter.

    `version` is the document version the caller's own write produced (the message
    carries it, like every stage message). Creates the `exports` row as `pending` when
    there is none; an existing row (an earlier pass) keeps its history.
    """
    await session.execute(
        insert(Export)
        .values(
            document_id=document_id,
            delivery_id=delivery_id_for(document_id),
            status=ExportStatus.PENDING,
        )
        .on_conflict_do_nothing(index_elements=[Export.document_id])
    )
    await enqueue_stage(
        session,
        StageMessage(
            document_id=document_id,
            stage=Stage.EXPORT,
            attempt=1,
            correlation_id=correlation_id,
            version=version,
        ),
    )


async def enqueue_export_after_approval(
    session: AsyncSession,
    *,
    document_id: uuid.UUID,
    doc_type: DocType | None,
    version: int,
    correlation_id: uuid.UUID | None = None,
) -> bool:
    """For the review action "approve": queue `export` when the type has an exporter.

    Call it in the transaction that writes APPROVED, with the version that write gave the
    document. Returns whether `export` was queued (False: APPROVED is final for the type).
    """
    if not has_exporter(doc_type):
        return False
    await enqueue_export(
        session,
        document_id=document_id,
        correlation_id=correlation_id or uuid.uuid4(),
        version=version,
    )
    return True


async def record_export_attempt(
    session: AsyncSession,
    *,
    document_id: uuid.UUID,
    status: ExportStatus,
    at: datetime,
    http_status: int | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
) -> None:
    """Count one finished delivery attempt and store how it ended.

    `status` is `delivered`, `retrying` or `failed`. `http_status` is the receiver's
    answer (None: no answer). An attempt without an error keeps the previous error as
    history. Creates the row when it is missing (a message queued before this table
    existed).
    """
    if status is ExportStatus.PENDING:
        raise ValueError("an attempt ends delivered, retrying or failed, not pending")
    if error_message is not None:
        error_message = error_message.replace("\x00", "")[:MAX_ERROR_LENGTH]
    if error_code is not None:
        error_code = error_code[:CODE_LENGTH]
    delivered_at = at if status is ExportStatus.DELIVERED else None
    statement = insert(Export).values(
        document_id=document_id,
        delivery_id=delivery_id_for(document_id),
        status=status,
        http_status=http_status,
        attempts=1,
        last_error_code=error_code,
        last_error=error_message,
        last_attempt_at=at,
        delivered_at=delivered_at,
    )
    excluded = statement.excluded
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[Export.document_id],
            set_={
                "status": excluded.status,
                "http_status": excluded.http_status,
                "attempts": Export.attempts + 1,
                "last_error_code": func.coalesce(excluded.last_error_code, Export.last_error_code),
                "last_error": func.coalesce(excluded.last_error, Export.last_error),
                "last_attempt_at": excluded.last_attempt_at,
                "delivered_at": excluded.delivered_at,
                "updated_at": func.now(),
            },
        )
    )
