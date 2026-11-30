from collections.abc import Callable
from subprocess import CompletedProcess

import asyncpg

from digital_mailroom.config import Settings

Alembic = Callable[..., CompletedProcess[str]]

ALL_TABLES = {
    "alembic_version",
    "users",
    "documents",
    "stage_runs",
    "validation_results",
    "outbox",
    "login_failures",
    "trainees",
    "exports",
}


async def _tables(settings: Settings) -> set[str]:
    connection = await asyncpg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        database=settings.postgres_db,
    )
    try:
        rows = await connection.fetch(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
        )
    finally:
        await connection.close()
    return {row["table_name"] for row in rows}


async def test_upgrade_downgrade_upgrade_round_trip_on_an_empty_database(
    empty_database: Settings, alembic: Alembic
) -> None:
    assert await _tables(empty_database) == set()

    up = alembic(empty_database, "upgrade", "head")
    assert up.returncode == 0, up.stderr
    assert await _tables(empty_database) == ALL_TABLES

    down = alembic(empty_database, "downgrade", "base")
    assert down.returncode == 0, down.stderr
    assert await _tables(empty_database) == {"alembic_version"}

    again = alembic(empty_database, "upgrade", "head")
    assert again.returncode == 0, again.stderr
    assert await _tables(empty_database) == ALL_TABLES


async def test_models_match_migrations(migrated_database: Settings, alembic: Alembic) -> None:
    result = alembic(migrated_database, "check")

    assert result.returncode == 0, result.stdout + result.stderr


async def test_upgrade_is_idempotent_at_head(migrated_database: Settings, alembic: Alembic) -> None:
    result = alembic(migrated_database, "upgrade", "head")

    assert result.returncode == 0, result.stderr
