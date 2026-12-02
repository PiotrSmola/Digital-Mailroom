"""Record the visible before/after values of a successful human action."""

from collections.abc import Mapping

from sqlalchemy.ext.asyncio import AsyncSession

from digital_mailroom.api.auth import CurrentUser
from digital_mailroom.db.models import Document, ReviewChange
from digital_mailroom.review.data import leaf_values


def record_review_change(
    session: AsyncSession,
    document: Document,
    user: CurrentUser,
    version: int,
    action: str,
    *,
    before: Mapping[str, object],
    after: Mapping[str, object],
) -> None:
    previous = dict(leaf_values(before))
    current = dict(leaf_values(after))
    changes = [
        {"path": path, "before": _text(previous.get(path)), "after": _text(current.get(path))}
        for path in dict.fromkeys((*previous, *current))
        if previous.get(path) != current.get(path)
    ]
    session.add(
        ReviewChange(
            document_id=document.id,
            version=version,
            actor_id=user.id,
            actor_name=user.display_name,
            action=action,
            changes=changes,
        )
    )


def _text(value: object) -> str | None:
    if isinstance(value, bool):
        return str(value).lower()
    return str(value) if value is not None else None
