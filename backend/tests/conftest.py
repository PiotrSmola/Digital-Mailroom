"""Shared fixtures.

Integration tests talk to the throwaway PostgreSQL and RabbitMQ from compose.test.yaml;
connection settings come from the environment of the `tests` service.
"""

import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from digital_mailroom.api.app import create_app
from digital_mailroom.api.auth import CurrentUser, hash_password, issue_token
from digital_mailroom.config import Settings, get_settings
from digital_mailroom.db.models import Department, User, UserRole
from digital_mailroom.db.session import create_engine, create_session_factory


@pytest.fixture(scope="session")
def settings() -> Settings:
    return get_settings()


@pytest.fixture
async def app(settings: Settings) -> AsyncIterator[FastAPI]:
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
        yield http


# ---------------------------------------------------------------------------------------
# Scratch databases: tests that write rows or run migrations never touch the shared test
# database; each gets a throwaway database inside the same PostgreSQL server.
# ---------------------------------------------------------------------------------------

BACKEND_DIR = Path(__file__).resolve().parents[1]


def run_alembic(settings: Settings, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the alembic CLI against the database named in `settings`."""
    env = {
        **os.environ,
        "POSTGRES_HOST": settings.postgres_host,
        "POSTGRES_PORT": str(settings.postgres_port),
        "POSTGRES_DB": settings.postgres_db,
        "POSTGRES_USER": settings.postgres_user,
        "POSTGRES_PASSWORD": settings.postgres_password.get_secret_value(),
    }
    return subprocess.run(  # noqa: S603
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


async def _admin_connection(settings: Settings) -> asyncpg.Connection:
    return await asyncpg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        database="postgres",
        timeout=10,
    )


@asynccontextmanager
async def scratch_database(settings: Settings) -> AsyncIterator[Settings]:
    """Create an empty database, yield settings pointing at it, drop it afterwards."""
    name = f"scratch_{uuid.uuid4().hex[:12]}"
    admin = await _admin_connection(settings)
    try:
        await admin.execute(f'CREATE DATABASE "{name}"')
    finally:
        await admin.close()
    try:
        yield settings.model_copy(update={"postgres_db": name})
    finally:
        admin = await _admin_connection(settings)
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        finally:
            await admin.close()


@pytest.fixture
async def empty_database(settings: Settings) -> AsyncIterator[Settings]:
    """Settings for a brand-new database with no tables at all."""
    async with scratch_database(settings) as scratch:
        yield scratch


@pytest.fixture
async def migrated_database(settings: Settings) -> AsyncIterator[Settings]:
    """Settings for a throwaway database migrated to `head`."""
    async with scratch_database(settings) as scratch:
        result = run_alembic(scratch, "upgrade", "head")
        assert result.returncode == 0, result.stderr
        yield scratch


@pytest.fixture
async def db_session(migrated_database: Settings) -> AsyncIterator[AsyncSession]:
    """A session on a migrated scratch database. Commit explicitly where a test needs it."""
    engine = create_engine(migrated_database)
    factory = create_session_factory(engine)
    try:
        async with factory() as session:
            yield session
    finally:
        await engine.dispose()


@pytest.fixture
def alembic() -> Callable[..., subprocess.CompletedProcess[str]]:
    return run_alembic


# ---------------------------------------------------------------------------------------
# API users: `make_user` creates a user in the scratch database of `migrated_database`.
# ---------------------------------------------------------------------------------------

TEST_PASSWORD = "correct horse battery staple"  # noqa: S105
# An origin in the default ALLOWED_ORIGINS: send it with cookie-authenticated POSTs.
TEST_ORIGIN = "http://localhost:8080"

MakeUser = Callable[..., Awaitable[CurrentUser]]


@pytest.fixture
def make_user(migrated_database: Settings) -> MakeUser:
    """`await make_user(role=UserRole.REVIEWER, department=Department.ACCOUNTING)`.

    The password is `TEST_PASSWORD`; the e-mail is unique unless given.
    """

    async def create(
        *,
        role: UserRole = UserRole.ADMIN,
        department: Department | None = None,
        email: str | None = None,
        password: str = TEST_PASSWORD,
        display_name: str = "Test User",
    ) -> CurrentUser:
        engine = create_engine(migrated_database)
        try:
            async with create_session_factory(engine)() as session, session.begin():
                user = User(
                    email=email or f"user-{uuid.uuid4().hex[:10]}@example.test",
                    password_hash=hash_password(password),
                    role=role,
                    department=department,
                    display_name=display_name,
                )
                session.add(user)
                await session.flush()
                return CurrentUser.from_row(user)
        finally:
            await engine.dispose()

    return create


@pytest.fixture
async def admin_headers(make_user: MakeUser, migrated_database: Settings) -> dict[str, str]:
    """`Authorization: Bearer <jwt>` of a new admin (no `Origin` needed with a bearer)."""
    admin = await make_user(role=UserRole.ADMIN)
    return {"Authorization": f"Bearer {issue_token(admin.id, migrated_database)}"}
