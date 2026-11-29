"""Which documents a user may see and act on: one rule for REST, GraphQL and WebSocket.

`docs/api/README.md`, "Roles and department scope":

- an `admin` sees every document;
- a `reviewer` sees the documents of their department, plus the documents they uploaded
  themselves that have no department yet (before classification, or type `unknown`);
- documents without a department that nobody uploaded (the seed, integrations without a
  user) are therefore visible to admins only.

A document outside the scope behaves exactly like a missing one (REST
`404 document_not_found`, GraphQL `document(id) = null`, no WebSocket events).

`scope_documents` narrows a query (REST, GraphQL); `can_see_values` is its in-memory
twin for code that has the values but no row (the WebSocket filters broker events by the
event's `department` and `uploaded_by`); `can_see` applies it to a loaded `Document`.
Tests check that the SQL and the in-memory versions agree on every combination.
"""

import uuid
from typing import Any

from sqlalchemy import Select, and_, false, or_, true
from sqlalchemy.sql.elements import ColumnElement

from digital_mailroom.api.auth import CurrentUser
from digital_mailroom.db.models import Department, Document


def document_scope_clause(user: CurrentUser) -> ColumnElement[bool]:
    """The WHERE condition of the documents `user` may see."""
    if user.is_admin:
        return true()
    if user.department is None:  # a reviewer always has one (CHECK constraint)
        return false()
    return or_(
        Document.department == Department(user.department),
        and_(Document.department.is_(None), Document.uploaded_by == user.id),
    )


def scope_documents[S: Select[*tuple[Any, ...]]](stmt: S, user: CurrentUser) -> S:
    """`stmt` (a SELECT over `documents`) restricted to the documents `user` may see.

    Any selection works (`select(Document)`, `select(Document.status, func.count())`);
    the statement must have `documents` in its FROM clause.
    """
    return stmt.where(document_scope_clause(user))


def can_see_values(
    department: str | None, uploaded_by: uuid.UUID | None, user: CurrentUser
) -> bool:
    """Whether `user` may see a document with this department and uploader."""
    if user.is_admin:
        return True
    if user.department is None:
        return False
    if department is not None:
        return str(department) == user.department
    return uploaded_by is not None and uploaded_by == user.id


def can_see(document: Document, user: CurrentUser) -> bool:
    """Whether `user` may see (and act on) this loaded document."""
    return can_see_values(document.department, document.uploaded_by, user)
