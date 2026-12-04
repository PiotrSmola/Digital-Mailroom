"""Review queue membership and the users who may manage an assignment."""

import uuid
from collections.abc import Sequence
from datetime import date, datetime
from typing import Final, cast

from sqlalchemy import Select, and_, or_, select
from sqlalchemy.sql.elements import ColumnElement

from digital_mailroom.api.auth import CurrentUser
from digital_mailroom.api.scope import can_see
from digital_mailroom.db.models import Department, Document, User, UserRole
from digital_mailroom.domain.document import DocType
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.pipeline.contracts import BUSINESS_TIME_ZONE

# The receiver's answer that refuses the data itself (`exports.http_status`): a person may
# correct the invoice and resubmit it. Any other refusal is only retried or rejected.
EXPORT_REFUSED_HTTP_STATUS: Final = 422


def can_correct_export(document: Document) -> bool:
    return (
        document.status is DocumentStatus.FAILED
        and document.doc_type is DocType.INVOICE
        and document.failed_stage is Stage.EXPORT
        and document.export_http_status == EXPORT_REFUSED_HTTP_STATUS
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
            cast("ColumnElement[int | None]", Document.export_http_status)
            == EXPORT_REFUSED_HTTP_STATUS,
        ),
    )


def review_today() -> date:
    return datetime.now(BUSINESS_TIME_ZONE).date()


def visible_assignee(document: Document, assignee: User | None) -> User | None:
    # A role or department change can leave an assignment pointing to a former reviewer.
    if assignee is not None and can_see(document, CurrentUser.from_row(assignee)):
        return assignee
    return None


def assigned_elsewhere(document: Document, user: CurrentUser, owner_id: uuid.UUID | None) -> bool:
    """A pending review assigned (`owner_id`, the visible assignee) to another user.

    Only the assignee and admins may then approve, reject, retry or reclassify it; an
    unassigned review is open to everyone in scope.
    """
    return (
        not user.is_admin
        and owner_id is not None
        and owner_id != user.id
        and review_pending(document)
    )


def can_edit_assignment(document: Document, user: CurrentUser, owner_id: uuid.UUID | None) -> bool:
    return (
        review_pending(document)
        and can_see(document, user)
        and (user.is_admin or owner_id in (None, user.id))
    )


def eligible_assignees(document: Document, user: CurrentUser) -> Select[User]:
    if not user.is_admin:
        return select(User).where(User.id == user.id)
    scope = _in_scope(assignee_scope(document))
    return select(User).where(or_(User.role == UserRole.ADMIN, scope))


# Who may take a review besides admins: the users of the document's department, or (no
# department yet) its uploader. Documents with the same scope have the same options.
type AssigneeScope = tuple[Department | None, uuid.UUID | None]


def assignee_scope(document: Document) -> AssigneeScope:
    if document.department is not None:
        return (document.department, None)
    return (None, document.uploaded_by)


def _in_scope(scope: AssigneeScope) -> ColumnElement[bool]:
    department, uploader = scope
    if department is not None:
        return User.department == department
    return User.id == uploader


def eligible_assignees_by_scope(scopes: Sequence[AssigneeScope]) -> Select[User]:
    """Every user eligible for any of `scopes` (admins included), in option order: the
    batched twin of `eligible_assignees` for an admin (`assignees_for_scope` splits it)."""
    return (
        select(User)
        .where(or_(User.role == UserRole.ADMIN, *(_in_scope(scope) for scope in set(scopes))))
        .order_by(User.display_name, User.id)
    )


def assignees_for_scope(users: Sequence[User], scope: AssigneeScope) -> list[User]:
    department, uploader = scope
    return [
        user
        for user in users
        if user.role is UserRole.ADMIN
        or (user.department == department if department is not None else user.id == uploader)
    ]
