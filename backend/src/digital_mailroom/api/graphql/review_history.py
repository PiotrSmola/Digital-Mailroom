"""A document's human review history, scoped exactly like the document itself."""

import uuid
from collections.abc import Sequence
from typing import Final

import strawberry
from sqlalchemy import select

from digital_mailroom.api.auth import CurrentUser
from digital_mailroom.api.graphql.context import Database
from digital_mailroom.api.graphql.scalars import DateTime
from digital_mailroom.api.schemas import camel_path
from digital_mailroom.api.scope import scope_documents
from digital_mailroom.db.models import Document, ReviewChange

PAGE_SIZE: Final = 20


@strawberry.type
class ReviewFieldChange:
    path: str
    before: str | None
    after: str | None


@strawberry.type
class ReviewHistoryEntry:
    version: int
    actor_name: str
    action: str
    at: DateTime
    changes: list[ReviewFieldChange]


@strawberry.type
class ReviewHistoryPage:
    entries: list[ReviewHistoryEntry]
    next_before_version: int | None


async def review_history_page(
    db: Database, user: CurrentUser, document_id: str, before_version: int | None
) -> ReviewHistoryPage:
    try:
        document = uuid.UUID(document_id)
    except ValueError:
        return ReviewHistoryPage(entries=[], next_before_version=None)
    statement = scope_documents(
        select(ReviewChange).join(Document, Document.id == ReviewChange.document_id), user
    ).where(ReviewChange.document_id == document)
    if before_version is not None:
        statement = statement.where(ReviewChange.version < before_version)
    rows: Sequence[ReviewChange] = await db.scalars(
        statement.order_by(ReviewChange.version.desc()).limit(PAGE_SIZE + 1)
    )
    return ReviewHistoryPage(
        entries=[
            ReviewHistoryEntry(
                version=row.version,
                actor_name=row.actor_name,
                action=row.action,
                at=DateTime(row.created_at),
                changes=[
                    ReviewFieldChange(
                        path=camel_path(change["path"] or ""),
                        before=change["before"],
                        after=change["after"],
                    )
                    for change in row.changes
                ],
            )
            for row in rows[:PAGE_SIZE]
        ],
        next_before_version=rows[PAGE_SIZE - 1].version if len(rows) > PAGE_SIZE else None,
    )
