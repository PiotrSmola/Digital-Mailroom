"""Async engine and session factory (SQLAlchemy 2 + asyncpg)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from digital_mailroom.config import Settings


def create_engine(settings: Settings) -> AsyncEngine:
    """Create the async engine for the configured PostgreSQL database."""
    return create_async_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
        connect_args={"timeout": 5},
        # Keep bound parameters (password hashes, document data) out of exception
        # messages and therefore out of the logs.
        # Limitation: this only hides SQLAlchemy's parameter list. Messages from the
        # driver or PostgreSQL itself can still echo a value, e.g. a unique violation's
        # DETAIL "Key (email)=(...) already exists". So never log user input on purpose,
        # and treat database exception text as potentially containing data.
        hide_parameters=True,
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create a session factory bound to `engine`.

    `expire_on_commit=False` keeps loaded attributes usable after commit, which is what
    async code needs (lazy refreshes would require an implicit await).
    """
    return async_sessionmaker(engine, expire_on_commit=False)


@asynccontextmanager
async def session_scope(factory: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    """Yield a session inside a transaction: commit on success, roll back on error."""
    async with factory() as session, session.begin():
        yield session
