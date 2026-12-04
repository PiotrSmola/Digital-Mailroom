import json
import uuid
from collections.abc import Callable
from pathlib import Path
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


BACKEND_DIR = Path(__file__).resolve().parents[2]
LINEAR_HISTORY = BACKEND_DIR / "tests" / "fixtures" / "migrations_7b6381b"


async def test_a_database_of_the_linear_history_upgrades_to_head(
    empty_database: Settings, alembic: Alembic, tmp_path: Path
) -> None:
    """Commit 7b6381b had the chain 0002 -> 0003 -> 0003_trainees -> 0004 (its files are
    under `tests/fixtures/migrations_7b6381b`). Such a database is stamped `0004`, whose
    ancestors today do not include 0003, so the merge runs 0003 again: it must be a
    no-op there."""
    versions = tmp_path / "versions"
    versions.mkdir()
    for source in LINEAR_HISTORY.glob("*.py.txt"):
        (versions / source.name.removesuffix(".txt")).write_text(source.read_text("utf-8"), "utf-8")
    ini = tmp_path / "alembic.ini"
    ini.write_text(
        "[alembic]\n"
        f"script_location = {BACKEND_DIR / 'alembic'}\n"
        f"version_locations = {versions}\n"
        f"prepend_sys_path = {BACKEND_DIR / 'src'}\n"
        "path_separator = os\n",
        "utf-8",
    )
    old = alembic(empty_database, "-c", str(ini), "upgrade", "head")
    assert old.returncode == 0, old.stderr
    assert await _version(empty_database) == {"0004"}

    upgraded = alembic(empty_database, "upgrade", "head")
    assert upgraded.returncode == 0, upgraded.stderr
    assert await _tables(empty_database) == ALL_TABLES
    check = alembic(empty_database, "check")
    assert check.returncode == 0, check.stdout + check.stderr


async def _version(settings: Settings) -> set[str]:
    connection = await asyncpg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        database=settings.postgres_db,
    )
    try:
        rows = await connection.fetch("SELECT version_num FROM alembic_version")
    finally:
        await connection.close()
    return {row["version_num"] for row in rows}


async def test_upgrade_to_0009_numbers_the_journal_and_splits_the_assignee(
    empty_database: Settings, alembic: Alembic
) -> None:
    """0009 on a journal written by 0008: entries numbered per document in version order
    (gaps and insertion order do not matter), the assignee text split into
    `assignee.id` / `assignee.display_name` (the id only where 0008 appended it), every
    other change and entry kept."""
    before = alembic(empty_database, "upgrade", "0008")
    assert before.returncode == 0, before.stderr
    anna_1, anna_2, bob = (uuid.UUID(int=number) for number in (1, 2, 3))
    first, second = uuid.UUID(int=101), uuid.UUID(int=102)
    connection = await _connect(empty_database)
    try:
        for user, name in ((anna_1, "Anna"), (anna_2, "Anna"), (bob, "Bob")):
            await connection.execute(
                "INSERT INTO users (id, email, password_hash, role, display_name) "
                "VALUES ($1, $2, 'x', 'admin', $3)",
                user,
                f"{user.int}@example.com",
                name,
            )
        for document, digit in ((first, "1"), (second, "2")):
            await connection.execute(
                """
                INSERT INTO documents
                (id, sha256, original_filename, stored_path, content_type, size_bytes,
                 reference_date)
                VALUES ($1, repeat($2, 64), 'a.pdf', 'a.pdf', 'application/pdf', 1,
                        DATE '2026-11-23')
                """,
                document,
                digit,
            )
        due = {"path": "due_on", "before": None, "after": "2026-12-10"}
        status = {"path": "status", "before": "NEEDS_REVIEW", "after": "APPROVED"}
        moved = {"path": "department", "before": "accounting", "after": "trainee_office"}
        rejected = {"path": "status", "before": "NEEDS_REVIEW", "after": "REJECTED"}
        journal = [  # not in version order, with gaps
            (first, 5, "approve", [status]),
            (first, 2, "assign", [{"path": "assignee", "before": None, "after": "Anna"}, due]),
            (
                first,
                3,
                "assign",
                [{"path": "assignee", "before": f"Anna ({anna_1})", "after": f"Anna ({anna_2})"}],
            ),
            (first, 4, "reclassify", [{"path": "assignee", "before": "Bob", "after": None}, moved]),
            (second, 7, "reject", [rejected]),
            (second, 3, "assign", [{"path": "assignee", "before": "Bob", "after": "Anna"}]),
        ]
        for document, version, action, changes in journal:
            await connection.execute(
                "INSERT INTO review_changes "
                "(document_id, version, actor_id, actor_name, action, changes) "
                "VALUES ($1, $2, $3, 'Admin', $4, $5::jsonb)",
                document,
                version,
                bob,
                action,
                json.dumps(changes),
            )

        after = alembic(empty_database, "upgrade", "head")
        assert after.returncode == 0, after.stderr
        rows = await connection.fetch(
            "SELECT document_id, sequence, version, action, changes FROM review_changes "
            "ORDER BY document_id, sequence"
        )
        assert [(row[0], row[1], row[2], row[3], json.loads(row[4])) for row in rows] == [
            (
                first,
                1,
                2,
                "assign",
                [{"path": "assignee.display_name", "before": None, "after": "Anna"}, due],
            ),
            (
                first,
                2,
                3,
                "assign",
                [{"path": "assignee.id", "before": str(anna_1), "after": str(anna_2)}],
            ),
            (
                first,
                3,
                4,
                "reclassify",
                [{"path": "assignee.display_name", "before": "Bob", "after": None}, moved],
            ),
            (first, 4, 5, "approve", [status]),
            (
                second,
                1,
                3,
                "assign",
                [{"path": "assignee.display_name", "before": "Bob", "after": "Anna"}],
            ),
            (second, 2, 7, "reject", [rejected]),
        ]
        versions = await connection.fetch("SELECT DISTINCT assignment_version FROM documents")
        assert [row[0] for row in versions] == [1]
    finally:
        await connection.close()
    check = alembic(empty_database, "check")
    assert check.returncode == 0, check.stdout + check.stderr


async def _connect(settings: Settings) -> asyncpg.Connection:
    return await asyncpg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        database=settings.postgres_db,
    )
