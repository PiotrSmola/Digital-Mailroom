"""Review queue membership and the users who may manage an assignment."""

import uuid
from datetime import date, datetime

from sqlalchemy import Select, and_, or_, select
from sqlalchemy.sql.elements import ColumnElement

from digital_mailroom.api.auth import CurrentUser
from digital_mailroom.api.scope import can_see
from digital_mailroom.db.models import Document, User, UserRole
from digital_mailroom.domain.document import DocType
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.export.webhook import INVALID_PAYLOAD_MESSAGE, WEBHOOK_REJECTED
from digital_mailroom.pipeline.contracts import BUSINESS_TIME_ZONE


def can_correct_export(document: Document) -> bool:
    message = document.last_error or ""
    return (
        document.status is DocumentStatus.FAILED
        and document.doc_type is DocType.INVOICE
        and document.failed_stage is Stage.EXPORT
        and document.last_error_code == WEBHOOK_REJECTED
        and (
            message == INVALID_PAYLOAD_MESSAGE or message.startswith(INVALID_PAYLOAD_MESSAGE + " ")
        )
    )


def review_pending(document: Document) -> bool:
    return document.status is DocumentStatus.NEEDS_REVIEW or can_correct_export(document)


def review_pending_clause() -> ColumnElement[bool]:
    return or_(
        Document.status == DocumentStatus.NEEDS_REVIEW,
        and_(
            Document.status == DocumentStatus.FAILED,
            Document.doc_type == DocType.INVOICE,
            Document.failed_stage == Stage.EXPORT,
            Document.last_error_code == WEBHOOK_REJECTED,
            or_(
                Document.last_error == INVALID_PAYLOAD_MESSAGE,
                Document.last_error.startswith(INVALID_PAYLOAD_MESSAGE + " ", autoescape=True),
            ),
        ),
    )


def review_today() -> date:
    return datetime.now(BUSINESS_TIME_ZONE).date()


def visible_assignee(document: Document, assignee: User | None) -> User | None:
    # A role or department change can leave an assignment pointing to a former reviewer.
    if assignee is not None and can_see(document, CurrentUser.from_row(assignee)):
        return assignee
    return None


def can_edit_assignment(document: Document, user: CurrentUser, owner_id: uuid.UUID | None) -> bool:
    return (
        review_pending(document)
        and can_see(document, user)
        and (user.is_admin or owner_id in (None, user.id))
    )


def eligible_assignees(document: Document, user: CurrentUser) -> Select[User]:
    if not user.is_admin:
        return select(User).where(User.id == user.id)
    same_scope = (
        User.department == document.department
        if document.department is not None
        else User.id == document.uploaded_by
    )
    return select(User).where(or_(User.role == UserRole.ADMIN, same_scope))
