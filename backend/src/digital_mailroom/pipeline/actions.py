"""Actions people take on documents outside the automatic pipeline.

- `retry_document`: the "Retry" ("Ponów") button for a FAILED document;
- `requeue_stuck_document`: an admin's "Retry" for a document stuck in a processing
  status (its stage message was lost, e.g. a broker outage or a purged queue);
- `reclassify_document`: a person picks the type of a document in NEEDS_REVIEW, which
  resumes processing at extraction.

The REST endpoints (`api/rest`, through `review.actions`) call them. Like the outbox
helpers they work inside the caller's transaction and never commit::

    async with session_factory() as session, session.begin():
        resumed = await retry_document(session, document_id)

Each one bumps the document version and puts the new version into the stage message it
queues (`StageMessage.version`), so any older message still around for the document is
skipped by the runner. `expected_version` (optional) is the version the person acted on:
when given and the document has another one, `DocumentVersionConflictError` is raised
and nothing is written.
"""

import dataclasses
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import case, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from digital_mailroom.db.models import Department, Document, ValidationResult
from digital_mailroom.domain.document import DocType
from digital_mailroom.domain.status import STAGE_INPUT, DocumentStatus, Stage, retry_status
from digital_mailroom.messaging.events import status_changed
from digital_mailroom.messaging.messages import StageMessage
from digital_mailroom.messaging.outbox import enqueue_event, enqueue_stage

# Statuses a stage consumes before a person is involved: a document stuck in one of them
# can be queued again (`requeue_stuck_document`). APPROVED is the export stage's input,
# which is not a "processing" status in the contract.
PROCESSING_STATUSES = frozenset(
    STAGE_INPUT[stage] for stage in (Stage.TEXT, Stage.CLASSIFY, Stage.EXTRACT, Stage.VALIDATE)
)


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


class DocumentNotStuckError(Exception):
    """A processing status, but not stuck (not old enough, or it changed meanwhile)."""

    code = "document_not_stuck"

    def __init__(self, document_id: uuid.UUID, status: DocumentStatus | None) -> None:
        super().__init__(f"document {document_id} is not stuck")
        self.document_id = document_id
        self.status = status


class DocumentNotReclassifiableError(DocumentStateError):
    """Only a document in NEEDS_REVIEW can get its type by hand."""

    code = "document_not_reclassifiable"
    required = DocumentStatus.NEEDS_REVIEW


class DocumentVersionConflictError(Exception):
    """The document's version is not the one the person acted on."""

    code = "document_version_conflict"

    def __init__(self, document_id: uuid.UUID, status: DocumentStatus, version: int) -> None:
        super().__init__(f"document {document_id} is at version {version}")
        self.document_id = document_id
        self.status = status  # the document's current status and version
        self.version = version


@dataclasses.dataclass(frozen=True, slots=True)
class ProcessingResumed:
    document_id: uuid.UUID
    stage: Stage  # the stage queued to run next
    status: DocumentStatus  # that stage's input status, which the document is now in
    correlation_id: uuid.UUID  # of the new pass through the pipeline
    version: int  # the document's new version (also in the queued message)
    department: Department | None = None  # the document's department now
    # The document's assignment version now (bumped when reclassification cleared the
    # assignment; `documents.assignment_version`).
    assignment_version: int = 1


# What every guarded update of this module returns (the event needs all of it).
_RETURNED = (
    Document.version,
    Document.department,
    Document.uploaded_by,
    Document.assignment_version,
)


def _assignment_after_move(*, moved: bool) -> dict[str, Any]:
    """UPDATE values for the review assignment when a document changes department.

    A move clears the assignee and the due date (they belonged to the old department's
    review) and bumps `assignment_version` when there was anything to clear.
    """
    if not moved:
        return {}
    assigned = or_(Document.review_assignee_id.is_not(None), Document.review_due_on.is_not(None))
    return {
        "review_assignee_id": None,
        "review_due_on": None,
        "assignment_version": case(
            (assigned, Document.assignment_version + 1), else_=Document.assignment_version
        ),
    }


def check_version(
    document_id: uuid.UUID, status: DocumentStatus, version: int, expected: int | None
) -> None:
    """Raise `DocumentVersionConflictError` when `expected` is given and differs."""
    if expected is not None and expected != version:
        raise DocumentVersionConflictError(document_id, status, version)


async def retry_document(
    session: AsyncSession, document_id: uuid.UUID, *, expected_version: int | None = None
) -> ProcessingResumed:
    """Resume a FAILED document from its failed stage, in the caller's transaction.

    Moves the document back to the input status of `failed_stage` (`failed_stage` is
    cleared; `last_error_code` / `last_error` stay as history), queues that stage with
    attempt 1, the new version and a new correlation id, and queues a status event.
    Raises `DocumentNotFoundError`, `DocumentVersionConflictError`, or
    `DocumentNotRetryableError` when the document is not FAILED (including when it
    changed concurrently); nothing is written then.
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
    check_version(document_id, status, current.version, expected_version)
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
            .returning(*_RETURNED)
            .execution_options(synchronize_session=False)
        )
    ).one_or_none()
    if row is None:
        raise DocumentNotRetryableError(document_id, None)
    return await _resume(
        session,
        document_id,
        failed_stage,
        resumed,
        version=row.version,
        department=row.department,
        previous_department=row.department,  # a retry keeps the department
        uploaded_by=row.uploaded_by,
        assignment_version=row.assignment_version,
    )


async def requeue_stuck_document(
    session: AsyncSession,
    document_id: uuid.UUID,
    *,
    stuck_before: datetime,
    expected_version: int | None = None,
) -> ProcessingResumed:
    """Queue again the stage of a document stuck in a processing status.

    "Stuck": the status is one of `PROCESSING_STATUSES` and `updated_at` is before
    `stuck_before` (the caller decides the threshold and who may do this). The status
    stays; the version grows, `updated_at` becomes now, the stage of the status is queued
    with attempt 1 and a new correlation id, and a `document.status_changed` event with
    the unchanged status goes out. Raises `DocumentNotFoundError`,
    `DocumentVersionConflictError`, `DocumentNotRetryableError` (not a processing status)
    or `DocumentNotStuckError` (not old enough, or changed concurrently).
    """
    current = (
        await session.execute(
            select(Document.status, Document.version, Document.updated_at).where(
                Document.id == document_id
            )
        )
    ).one_or_none()
    if current is None:
        raise DocumentNotFoundError(document_id)
    status: DocumentStatus = current.status
    check_version(document_id, status, current.version, expected_version)
    if status not in PROCESSING_STATUSES:
        raise DocumentNotRetryableError(document_id, status)
    if current.updated_at >= stuck_before:
        raise DocumentNotStuckError(document_id, status)

    stage = next(stage for stage, expected in STAGE_INPUT.items() if expected is status)
    row = (
        await session.execute(
            update(Document)
            .where(
                Document.id == document_id,
                Document.status == status,
                Document.version == current.version,
                Document.updated_at < stuck_before,
            )
            .values(version=Document.version + 1)  # `updated_at` follows (onupdate)
            .returning(*_RETURNED)
            .execution_options(synchronize_session=False)
        )
    ).one_or_none()
    if row is None:
        raise DocumentNotStuckError(document_id, None)
    return await _resume(
        session,
        document_id,
        stage,
        status,
        version=row.version,
        department=row.department,
        previous_department=row.department,
        uploaded_by=row.uploaded_by,
        assignment_version=row.assignment_version,
    )


async def reclassify_document(
    session: AsyncSession,
    document_id: uuid.UUID,
    doc_type: DocType,
    department: Department,
    *,
    expected_version: int | None = None,
) -> ProcessingResumed:
    """Set the type a person chose for a NEEDS_REVIEW document and resume at extraction.

    In the caller's transaction: guarded update to CLASSIFIED with `doc_type` and
    `department` (the caller maps the type to its department), `extracted` and `final`
    cleared (a move to another department also clears the review assignee and due date,
    `_assignment_after_move`), the findings of classification and of every later stage deleted (they
    describe the old type), then `extract` queued with the new version and a status
    event. Raises ValueError for `DocType.UNKNOWN`, `DocumentNotFoundError`,
    `DocumentVersionConflictError`, or `DocumentNotReclassifiableError` (not
    NEEDS_REVIEW, or changed concurrently); nothing is written then.
    """
    if doc_type is DocType.UNKNOWN:
        raise ValueError("a document cannot be reclassified as unknown")
    current = (
        await session.execute(
            select(Document.status, Document.version, Document.department).where(
                Document.id == document_id
            )
        )
    ).one_or_none()
    if current is None:
        raise DocumentNotFoundError(document_id)
    status: DocumentStatus = current.status
    check_version(document_id, status, current.version, expected_version)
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
                **_assignment_after_move(moved=current.department != department),
                extracted=None,
                final=None,
                version=Document.version + 1,
            )
            .returning(*_RETURNED)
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
        session,
        document_id,
        Stage.EXTRACT,
        DocumentStatus.CLASSIFIED,
        version=row.version,
        department=row.department,
        previous_department=current.department,
        uploaded_by=row.uploaded_by,
        assignment_version=row.assignment_version,
    )


async def _resume(
    session: AsyncSession,
    document_id: uuid.UUID,
    stage: Stage,
    status: DocumentStatus,
    *,
    version: int,
    department: Department | None,
    previous_department: Department | None,
    uploaded_by: uuid.UUID | None,
    assignment_version: int,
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
        status_changed(
            document_id,
            status=status,
            version=version,
            department=department,
            previous_department=previous_department,
            uploaded_by=uploaded_by,
            assignment_version=assignment_version,
        ),
    )
    return ProcessingResumed(
        document_id=document_id,
        stage=stage,
        status=status,
        correlation_id=correlation_id,
        version=version,
        department=department,
        assignment_version=assignment_version,
    )
