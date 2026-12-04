"""Record the visible before/after values of a successful human action.

Every entry gets the next `sequence` of its document. Callers hold the document's row lock
(`review.actions.load_document(lock=True)`), so two entries of one document never race
for a number. Values are flattened to leaf paths (`assignee.id`, `invoice.payment.due_date`;
the API shows them in camelCase) and stored as text; the paths per action are listed in
`docs/api/README.md` ("Review history").
"""

from collections.abc import Mapping

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from digital_mailroom.api.auth import CurrentUser
from digital_mailroom.db.models import Document, ReviewChange, User
from digital_mailroom.review.codes import ReviewAction
from digital_mailroom.review.data import leaf_values


def assignee_value(user: User | None) -> dict[str, str] | None:
    """The assignee as the journal stores it: its id and its display name at the time."""
    if user is None:
        return None
    return {"id": str(user.id), "display_name": user.display_name}


async def record_review_change(
    session: AsyncSession,
    document: Document,
    user: CurrentUser,
    version: int,
    action: ReviewAction,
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
    last = await session.scalar(
        select(func.max(ReviewChange.sequence)).where(ReviewChange.document_id == document.id)
    )
    session.add(
        ReviewChange(
            document_id=document.id,
            sequence=(last or 0) + 1,
            version=version,
            actor_id=user.id,
            actor_name=user.display_name,
            action=action.value,
            changes=changes,
        )
    )
    await session.flush()


def _text(value: object) -> str | None:
    if isinstance(value, bool):
        return str(value).lower()
    return str(value) if value is not None else None
