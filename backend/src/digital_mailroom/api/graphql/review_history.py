"""A document's human review history, scoped exactly like the document itself."""

import uuid
from collections.abc import Sequence
from typing import Final

import strawberry
from sqlalchemy import select

from digital_mailroom.api.auth import CurrentUser
from digital_mailroom.api.graphql import enums
from digital_mailroom.api.graphql.context import Database
from digital_mailroom.api.graphql.scalars import DateTime
from digital_mailroom.api.schemas import camel_path
from digital_mailroom.api.scope import scope_documents
from digital_mailroom.db.models import Document, ReviewChange
from digital_mailroom.log import get_logger

logger = get_logger(__name__)

PAGE_SIZE: Final = 20


@strawberry.type
class ReviewFieldChange:
    path: str
    before: str | None
    after: str | None


@strawberry.type
class ReviewHistoryEntry:
    sequence: int
    version: int
    actor_name: str
    action: enums.ReviewAction
    at: DateTime
    changes: list[ReviewFieldChange]


@strawberry.type
class ReviewHistoryPage:
    entries: list[ReviewHistoryEntry]
    next_before_sequence: int | None


async def review_history_page(
    db: Database, user: CurrentUser, document_id: str, before_sequence: int | None
) -> ReviewHistoryPage:
    try:
        document = uuid.UUID(document_id)
    except ValueError:
        return ReviewHistoryPage(entries=[], next_before_sequence=None)
    statement = scope_documents(
        select(ReviewChange).join(Document, Document.id == ReviewChange.document_id), user
    ).where(ReviewChange.document_id == document)
    if before_sequence is not None:
        statement = statement.where(ReviewChange.sequence < before_sequence)
    rows: Sequence[ReviewChange] = await db.scalars(
        statement.order_by(ReviewChange.sequence.desc()).limit(PAGE_SIZE + 1)
    )
    page = rows[:PAGE_SIZE]
    return ReviewHistoryPage(
        entries=[
            ReviewHistoryEntry(
                sequence=row.sequence,
                version=row.version,
                actor_name=row.actor_name,
                action=action,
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
            for row in page
            if (action := _action(row)) is not None
        ],
        next_before_sequence=page[-1].sequence if len(rows) > PAGE_SIZE else None,
    )


def _action(row: ReviewChange) -> enums.ReviewAction | None:
    """The entry's action; an unknown one (a bug, or a newer backend) is logged and the
    entry dropped, so one unexpected row never fails the journal."""
    action = enums.from_backend(enums.ReviewAction, row.action)
    if action is None:
        logger.warning("graphql_unknown_code", code_family="ReviewAction", code=row.action)
    return action
