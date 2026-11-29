"""Builders for `DocumentEvent`, the broker message behind the panel's live updates.

Every writer that changes a document's status (intake, the stage runner, the review and
retry actions) queues one event in the same transaction (`messaging.outbox.enqueue_event`)
and builds it here, so the fields `docs/api/events.md` relies on are always filled in the
same way:

- `version`: the document's version *after* the change (what GraphQL then returns as
  `Document.version`);
- `department`: the department after the change;
- `previous_department`: the department the document had right *before* the change, set
  even when the change kept it (None means "it had none", never "unknown"); the API sends
  `document.removed` to a reviewer who could see the document before but not after;
- `uploaded_by`: `documents.uploaded_by` (None for the seed and integrations without a
  user), for the reviewer's "own uploads without a department" rule.

Typical use, with the values the guarded UPDATE returned::

    row = (await session.execute(
        update(Document)....returning(Document.version, Document.department,
                                      Document.uploaded_by)
    )).one()
    await enqueue_event(session, status_changed(
        document_id, status=new_status, version=row.version, department=row.department,
        previous_department=department_before, uploaded_by=row.uploaded_by,
    ))
"""

import uuid
from datetime import datetime

from digital_mailroom.db.models import Department
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.messaging.messages import DocumentEvent, DocumentEventType, utc_now

__all__ = ["document_created", "status_changed"]


def _department(value: str | None) -> Department | None:
    return Department(value) if value is not None else None


def _previous(value: str | Department | None) -> str | None:
    return str(value) if value is not None else None


def document_created(
    document_id: uuid.UUID,
    *,
    version: int,
    uploaded_by: uuid.UUID | None,
    status: DocumentStatus = DocumentStatus.RECEIVED,
    department: str | None = None,
    at: datetime | None = None,
) -> DocumentEvent:
    """`document.created` for a new document (intake): RECEIVED, no department yet."""
    return DocumentEvent(
        type=DocumentEventType.CREATED,
        document_id=document_id,
        status=status,
        department=_department(department),
        at=at or utc_now(),
        version=version,
        previous_department=None,
        uploaded_by=uploaded_by,
    )


def status_changed(
    document_id: uuid.UUID,
    *,
    status: DocumentStatus,
    version: int,
    department: str | None,
    previous_department: str | None,
    uploaded_by: uuid.UUID | None,
    at: datetime | None = None,
) -> DocumentEvent:
    """`document.status_changed`: any status change, or an admin's retry of a stuck one.

    All arguments but `at` are required on purpose: a writer that does not know the
    department before its change, or the uploader, should read them in its UPDATE's
    RETURNING clause (or its earlier SELECT) rather than guess.
    """
    return DocumentEvent(
        type=DocumentEventType.STATUS_CHANGED,
        document_id=document_id,
        status=status,
        department=_department(department),
        at=at or utc_now(),
        version=version,
        previous_department=_previous(previous_department),
        uploaded_by=uploaded_by,
    )
