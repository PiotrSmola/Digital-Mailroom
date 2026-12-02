from collections.abc import Callable
from subprocess import CompletedProcess

import asyncpg

from digital_mailroom.config import Settings

Alembic = Callable[..., CompletedProcess[str]]

ALL_TABLES = {
    "alembic_version",
    "users",
    "documents",
    "review_changes",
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


async def test_upgrade_replaces_legacy_json_nulls(
    empty_database: Settings, alembic: Alembic
) -> None:
    before = alembic(empty_database, "upgrade", "0005")
    assert before.returncode == 0, before.stderr
    connection = await asyncpg.connect(
        host=empty_database.postgres_host,
        port=empty_database.postgres_port,
        user=empty_database.postgres_user,
        password=empty_database.postgres_password.get_secret_value(),
        database=empty_database.postgres_db,
    )
    try:
        await connection.execute("""
            INSERT INTO documents
            (id, sha256, original_filename, stored_path, content_type, size_bytes,
             reference_date, extracted, final)
            VALUES (gen_random_uuid(), repeat('a', 64), 'a.pdf', 'a.pdf', 'application/pdf', 1,
                    DATE '2026-11-23', '{"number": "FV/1"}', 'null'),
                   (gen_random_uuid(), repeat('b', 64), 'b.pdf', 'b.pdf', 'application/pdf', 1,
                    DATE '2026-11-23', 'null', '{"number": "FV/2"}')
            """)
        after = alembic(empty_database, "upgrade", "head")
        assert after.returncode == 0, after.stderr
        rows = await connection.fetch("""
            SELECT extracted IS NULL, final IS NULL, coalesce(final, extracted)->>'number'
            FROM documents ORDER BY sha256
            """)
        assert [tuple(row) for row in rows] == [(False, True, "FV/1"), (True, False, "FV/2")]
    finally:
        await connection.close()
