"""Per-request GraphQL context: the user, one database session and the DataLoaders.

Strawberry resolves sibling fields concurrently (`asyncio.gather`), and DataLoaders of
different kinds dispatch in the same event-loop tick, but one `AsyncSession` may run only
one statement at a time. `Database` therefore serialises every statement of a request
behind one lock; the batching still keeps the number of statements independent of the
number of documents (one per loader kind and level, `test_api_graphql_dataloaders.py`).
"""

import asyncio
import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from strawberry.dataloader import DataLoader
from strawberry.fastapi import BaseContext

from digital_mailroom.api.auth import CurrentUser
from digital_mailroom.config import Settings
from digital_mailroom.db.models import StageRun, User, ValidationResult
from digital_mailroom.review.assignments import (
    AssigneeScope,
    assignees_for_scope,
    eligible_assignees_by_scope,
    review_today,
)


class Database:
    """The request's session, one statement at a time."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._lock = asyncio.Lock()

    async def rows(self, statement: Select[*tuple[Any, ...]]) -> Sequence[Any]:
        async with self._lock:
            result = await self._session.execute(statement)
            rows: Sequence[Any] = result.all()
            return rows

    async def scalars(self, statement: Select[*tuple[Any, ...]]) -> Sequence[Any]:
        async with self._lock:
            result = await self._session.scalars(statement)
            values: Sequence[Any] = result.all()
            return values

    async def scalar(self, statement: Select[*tuple[Any, ...]]) -> Any:
        async with self._lock:
            return await self._session.scalar(statement)


class Loaders:
    """Batch loaders for what documents nest: stage runs, findings, users, and the users
    an admin may assign a review to (per department, or per uploader without one)."""

    def __init__(self, db: Database) -> None:
        self._db = db
        self.stage_runs = DataLoader[uuid.UUID, list[StageRun]](load_fn=self._stage_runs)
        self.validation_results = DataLoader[uuid.UUID, list[ValidationResult]](
            load_fn=self._validation_results
        )
        self.users = DataLoader[uuid.UUID, User | None](load_fn=self._users)
        self.assignee_options = DataLoader[AssigneeScope, list[User]](
            load_fn=self._assignee_options
        )

    async def _stage_runs(self, keys: list[uuid.UUID]) -> list[list[StageRun]]:
        runs: Sequence[StageRun] = await self._db.scalars(
            select(StageRun)
            .where(StageRun.document_id.in_(keys))
            .order_by(StageRun.started_at, StageRun.id)
        )
        grouped: defaultdict[uuid.UUID, list[StageRun]] = defaultdict(list)
        for run in runs:
            grouped[run.document_id].append(run)
        return [grouped[key] for key in keys]

    async def _validation_results(self, keys: list[uuid.UUID]) -> list[list[ValidationResult]]:
        rows: Sequence[ValidationResult] = await self._db.scalars(
            select(ValidationResult)
            .where(ValidationResult.document_id.in_(keys))
            .order_by(ValidationResult.id)
        )
        grouped: defaultdict[uuid.UUID, list[ValidationResult]] = defaultdict(list)
        for row in rows:
            grouped[row.document_id].append(row)
        return [grouped[key] for key in keys]

    async def _users(self, keys: list[uuid.UUID]) -> list[User | None]:
        users: Sequence[User] = await self._db.scalars(select(User).where(User.id.in_(keys)))
        by_id = {user.id: user for user in users}
        return [by_id.get(key) for key in keys]

    async def _assignee_options(self, keys: list[AssigneeScope]) -> list[list[User]]:
        users: Sequence[User] = await self._db.scalars(eligible_assignees_by_scope(keys))
        return [assignees_for_scope(users, key) for key in keys]


class GraphQLContext(BaseContext):
    """What every resolver gets as `info.context`."""

    def __init__(self, *, user: CurrentUser, session: AsyncSession, settings: Settings) -> None:
        super().__init__()
        self.user = user
        self.settings = settings
        self.review_day = review_today()
        self.db = Database(session)
        self.loaders = Loaders(self.db)
        # One "now" per request, so every document of a response is judged alike
        # (e.g. whether a processing document is stuck).
        self.now = datetime.now(UTC)
