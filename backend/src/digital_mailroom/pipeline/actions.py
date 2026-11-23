"""Actions people take on documents outside the automatic pipeline.

- `retry_document`: the "Retry" ("Ponów") button for a FAILED document;
- `reclassify_document`: a person picks the type of a document in NEEDS_REVIEW, which
  resumes processing at extraction.

The REST endpoints (stage 4) call them. Like the outbox helpers they work inside the
caller's transaction and never commit::

    async with session_factory() as session, session.begin():
        resumed = await retry_document(session, document_id)

Each one bumps the document version and puts the new version into the stage message it
queues (`StageMessage.version`), so any older message still around for the document is
skipped by the runner.
"""

import dataclasses
import uuid

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from digital_mailroom.db.models import Department, Document, ValidationResult
from digital_mailroom.domain.document import DocType
from digital_mailroom.domain.status import DocumentStatus, Stage, retry_status
from digital_mailroom.messaging.messages import (
    DocumentEvent,
    DocumentEventType,
    StageMessage,
    utc_now,
)
from digital_mailroom.messaging.outbox import enqueue_event, enqueue_stage


class DocumentNotFoundError(LookupError):
    code = "document_not_found"

    def __init__(self, document_id: uuid.UUID) -> None:
        super().__init__(f"document {document_id} does not exist")
        self.document_id = document_id


class DocumentStateError(Exception):
    """The document is not in the status the action needs (or it changed meanwhile)."""

    code = "document_state_conflict"
    required: DocumentStatus

    def __init__(self, document_id: uuid.UUID, status: DocumentStatus | None) -> None:
        shown = status.value if status is not None else "changed"
        super().__init__(f"document {document_id} is {shown}, not {self.required.value}")
        self.document_id = document_id
        self.status = status  # None: it changed while the action ran


class DocumentNotRetryableError(DocumentStateError):
    """Only a FAILED document can be retried."""

    code = "document_not_retryable"
    required = DocumentStatus.FAILED


class DocumentNotReclassifiableError(DocumentStateError):
    """Only a document in NEEDS_REVIEW can get its type by hand."""

    code = "document_not_reclassifiable"
    required = DocumentStatus.NEEDS_REVIEW


@dataclasses.dataclass(frozen=True, slots=True)
class ProcessingResumed:
    document_id: uuid.UUID
    stage: Stage  # the stage queued to run next
    status: DocumentStatus  # that stage's input status, which the document is now in
    correlation_id: uuid.UUID  # of the new pass through the pipeline
    version: int  # the document's new version (also in the queued message)


async def retry_document(session: AsyncSession, document_id: uuid.UUID) -> ProcessingResumed:
    """Resume a FAILED document from its failed stage, in the caller's transaction.

    Moves the document back to the input status of `failed_stage` (`failed_stage` is
    cleared; `last_error_code` / `last_error` stay as history), queues that stage with
    attempt 1, the new version and a new correlation id, and queues a status event.
    Raises `DocumentNotFoundError`, or `DocumentNotRetryableError` when the document is
    not FAILED (including when it changed concurrently); nothing is written then.
    """
    current = (
        await session.execute(
            select(Document.status, Document.failed_stage, Document.version).where(
                Document.id == document_id
            )
        )
    ).one_or_none()
    if current is None:
        raise DocumentNotFoundError(document_id)
    status: DocumentStatus = current.status
    failed_stage: Stage | None = current.failed_stage
    if status is not DocumentStatus.FAILED or failed_stage is None:
        raise DocumentNotRetryableError(document_id, status)

    resumed = retry_status(failed_stage)
    row = (
        await session.execute(
            update(Document)
            .where(
                Document.id == document_id,
                Document.status == DocumentStatus.FAILED,
                Document.version == current.version,
            )
            .values(status=resumed, failed_stage=None, version=Document.version + 1)
            .returning(Document.version, Document.department)
            .execution_options(synchronize_session=False)
        )
    ).one_or_none()
    if row is None:
        raise DocumentNotRetryableError(document_id, None)
    return await _resume(session, document_id, failed_stage, resumed, row.version, row.department)


async def reclassify_document(
    session: AsyncSession, document_id: uuid.UUID, doc_type: DocType, department: Department
) -> ProcessingResumed:
    """Set the type a person chose for a NEEDS_REVIEW document and resume at extraction.

    In the caller's transaction: guarded update to CLASSIFIED with `doc_type` and
    `department` (the caller maps the type to its department), `extracted` and `final`
    cleared, the findings of classification and of every later stage deleted (they
    describe the old type), then `extract` queued with the new version and a status
    event. Raises ValueError for `DocType.UNKNOWN`, `DocumentNotFoundError`, or
    `DocumentNotReclassifiableError` (not NEEDS_REVIEW, or changed concurrently); nothing
    is written then.
    """
    if doc_type is DocType.UNKNOWN:
        raise ValueError("a document cannot be reclassified as unknown")
    current = (
        await session.execute(
            select(Document.status, Document.version).where(Document.id == document_id)
        )
    ).one_or_none()
    if current is None:
        raise DocumentNotFoundError(document_id)
    status: DocumentStatus = current.status
    if status is not DocumentStatus.NEEDS_REVIEW:
        raise DocumentNotReclassifiableError(document_id, status)

    row = (
        await session.execute(
            update(Document)
            .where(
                Document.id == document_id,
                Document.status == DocumentStatus.NEEDS_REVIEW,
                Document.version == current.version,
            )
            .values(
                status=DocumentStatus.CLASSIFIED,
                doc_type=doc_type,
                department=department,
                extracted=None,
                final=None,
                version=Document.version + 1,
            )
            .returning(Document.version, Document.department)
            .execution_options(synchronize_session=False)
        )
    ).one_or_none()
    if row is None:
        raise DocumentNotReclassifiableError(document_id, None)
    stale = (Stage.CLASSIFY, Stage.EXTRACT, Stage.VALIDATE, Stage.EXPORT)
    await session.execute(
        delete(ValidationResult).where(
            ValidationResult.document_id == document_id, ValidationResult.stage.in_(stale)
        )
    )
    return await _resume(
        session, document_id, Stage.EXTRACT, DocumentStatus.CLASSIFIED, row.version, row.department
    )


async def _resume(
    session: AsyncSession,
    document_id: uuid.UUID,
    stage: Stage,
    status: DocumentStatus,
    version: int,
    department: Department | None,
) -> ProcessingResumed:
    """Queue `stage` for the document (a new pass, new correlation id) and a status event."""
    correlation_id = uuid.uuid4()
    await enqueue_stage(
        session,
        StageMessage(
            document_id=document_id,
            stage=stage,
            attempt=1,
            correlation_id=correlation_id,
            version=version,
        ),
    )
    await enqueue_event(
        session,
        DocumentEvent(
            type=DocumentEventType.STATUS_CHANGED,
            document_id=document_id,
            status=status,
            department=department,
            at=utc_now(),
        ),
    )
    return ProcessingResumed(
        document_id=document_id,
        stage=stage,
        status=status,
        correlation_id=correlation_id,
        version=version,
    )
