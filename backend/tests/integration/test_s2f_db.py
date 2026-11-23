"""Stage 2 foundation, QA: what PostgreSQL itself enforces for the pipeline tables.

Everything is written as raw SQL where the point is the database (the ORM validates enum
strings before they get there). Each test runs in a scratch database and rolls back.
"""

import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime
from subprocess import CompletedProcess

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from digital_mailroom.config import Settings
from digital_mailroom.db.models import Department, Document
from digital_mailroom.db.session import create_engine
from digital_mailroom.domain.document import ContentKind, DocType, FieldState
from digital_mailroom.domain.status import DocumentStatus, Stage, StageOutcome
from digital_mailroom.pipeline.contracts import DocumentSnapshot

Alembic = Callable[..., CompletedProcess[str]]

DOC_COLUMNS = "sha256, original_filename, stored_path, content_type, size_bytes, reference_date"
DOC_VALUES = "'{sha}', 'f.pdf', 'documents/00/x.pdf', 'application/pdf', 1, '2026-11-23'"


T00 = datetime(2026, 11, 23, 10, 0, 0, tzinfo=UTC)
T01 = datetime(2026, 11, 23, 10, 0, 1, tzinfo=UTC)


def _sha() -> str:
    return uuid.uuid4().hex * 2


async def _insert_document(session: AsyncSession, **columns: object) -> uuid.UUID:
    """INSERT a document with raw SQL, `columns` overriding or adding to the defaults."""
    values: dict[str, object] = {
        "sha256": _sha(),
        "original_filename": "f.pdf",
        "stored_path": "documents/00/x.pdf",
        "content_type": "application/pdf",
        "size_bytes": 1,
        "reference_date": date(2026, 11, 23),
    }
    values.update(columns)
    names = ", ".join(values)
    params = ", ".join(f":{name}" for name in values)
    statement = f"INSERT INTO documents ({names}) VALUES ({params}) RETURNING id"  # noqa: S608
    result = await session.execute(text(statement).bindparams(**values))
    return uuid.UUID(str(result.scalar_one()))


async def _insert_stage_run(session: AsyncSession, document_id: uuid.UUID, **over: object) -> None:
    values: dict[str, object] = {
        "document_id": document_id,
        "stage": "text",
        "attempt": 1,
        "started_at": T00,
        "finished_at": T01,
        "outcome": "ok",
    }
    values.update(over)
    names = ", ".join(values)
    params = ", ".join(f":{name}" for name in values)
    await session.execute(
        text(f"INSERT INTO stage_runs ({names}) VALUES ({params})").bindparams(**values)  # noqa: S608
    )


async def _insert_finding(session: AsyncSession, document_id: uuid.UUID, **over: object) -> None:
    values: dict[str, object] = {
        "document_id": document_id,
        "stage": "validate",
        "code": "totals",
        "passed": True,
    }
    values.update(over)
    names = ", ".join(values)
    params = ", ".join(f":{name}" for name in values)
    await session.execute(
        text(f"INSERT INTO validation_results ({names}) VALUES ({params})").bindparams(**values)  # noqa: S608
    )


def _violated(error: DBAPIError) -> str:
    return str(error.orig)


# ------------------------------------------------------------------- enums via CHECK


@pytest.mark.parametrize(
    ("column", "values"),
    [
        ("status", [s.value for s in DocumentStatus]),
        ("content_kind", [s.value for s in ContentKind]),
        ("doc_type", [s.value for s in DocType]),
        ("department", [s.value for s in Department]),
    ],
)
async def test_every_enum_member_is_accepted_by_its_check(
    db_session: AsyncSession, column: str, values: list[str]
) -> None:
    for value in values:
        extra: dict[str, object] = {column: value}
        if value == "FAILED":
            extra["failed_stage"] = "text"
        await _insert_document(db_session, **extra)
    count = (await db_session.execute(text("SELECT count(*) FROM documents"))).scalar_one()
    assert count == len(values)


async def test_every_stage_and_outcome_and_field_state_is_accepted(
    db_session: AsyncSession,
) -> None:
    document_id = await _insert_document(db_session)
    for stage in Stage:
        await _insert_document(
            db_session, status="FAILED", failed_stage=stage.value
        )  # documents.failed_stage CHECK
        for outcome in StageOutcome:
            await _insert_stage_run(
                db_session, document_id, stage=stage.value, outcome=outcome.value
            )
        for state in (None, *FieldState):
            await _insert_finding(
                db_session,
                document_id,
                stage=stage.value,
                field_state=state.value if state else None,
            )


@pytest.mark.parametrize(
    ("column", "bad"),
    [
        ("status", "DONE"),
        ("status", "received"),
        ("status", ""),
        ("content_kind", "pdf"),
        ("content_kind", "XML"),
        ("doc_type", "contract"),
        ("department", "sales"),
        ("failed_stage", "ocr"),
    ],
)
async def test_documents_reject_values_outside_the_enum(
    db_session: AsyncSession, column: str, bad: str
) -> None:
    extra: dict[str, object] = {column: bad}
    if column != "status":
        extra["status"] = "FAILED"
    if column != "failed_stage" and extra.get("status") == "FAILED":
        extra["failed_stage"] = "text"
    with pytest.raises(IntegrityError) as caught:
        await _insert_document(db_session, **extra)
    assert f"ck_documents_{column}" in _violated(caught.value)


@pytest.mark.parametrize(
    ("column", "bad"), [("stage", "ocr"), ("stage", "TEXT"), ("outcome", "done"), ("outcome", "OK")]
)
async def test_stage_runs_reject_values_outside_the_enum(
    db_session: AsyncSession, column: str, bad: str
) -> None:
    document_id = await _insert_document(db_session)
    with pytest.raises(IntegrityError) as caught:
        await _insert_stage_run(db_session, document_id, **{column: bad})
    assert f"ck_stage_runs_{column}" in _violated(caught.value)


@pytest.mark.parametrize(("column", "bad"), [("stage", "ocr"), ("field_state", "maybe")])
async def test_validation_results_reject_values_outside_the_enum(
    db_session: AsyncSession, column: str, bad: str
) -> None:
    document_id = await _insert_document(db_session)
    with pytest.raises(IntegrityError) as caught:
        await _insert_finding(db_session, document_id, **{column: bad})
    assert f"ck_validation_results_{column}" in _violated(caught.value)


# ------------------------------------------------------------ failed_stage iff FAILED


@pytest.mark.parametrize(
    ("status", "failed_stage", "ok"),
    [
        ("FAILED", "text", True),
        ("FAILED", "export", True),
        ("FAILED", None, False),
        ("RECEIVED", None, True),
        ("RECEIVED", "text", False),
        ("NEEDS_REVIEW", "extract", False),
        ("EXPORTED", "export", False),
    ],
)
async def test_failed_stage_is_set_if_and_only_if_the_status_is_failed(
    db_session: AsyncSession, status: str, failed_stage: str | None, ok: bool
) -> None:
    if ok:
        await _insert_document(db_session, status=status, failed_stage=failed_stage)
        return
    with pytest.raises(IntegrityError) as caught:
        await _insert_document(db_session, status=status, failed_stage=failed_stage)
    assert "ck_documents_failed_stage_iff_failed" in _violated(caught.value)


async def test_failed_stage_must_change_together_with_the_status_on_update(
    db_session: AsyncSession,
) -> None:
    document_id = await _insert_document(db_session)
    await db_session.execute(
        text("UPDATE documents SET status = 'FAILED', failed_stage = 'classify' WHERE id = :id"),
        {"id": document_id},
    )
    # a retry must clear failed_stage in the same statement
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await db_session.execute(
                text("UPDATE documents SET status = 'TEXT_READY' WHERE id = :id"),
                {"id": document_id},
            )
    await db_session.execute(
        text("UPDATE documents SET status = 'TEXT_READY', failed_stage = NULL WHERE id = :id"),
        {"id": document_id},
    )


# ---------------------------------------------------------------- numeric CHECKs, unique


@pytest.mark.parametrize(
    ("column", "value", "constraint"),
    [("size_bytes", -1, "size_not_negative"), ("version", 0, "version_positive")],
)
async def test_document_numeric_checks(
    db_session: AsyncSession, column: str, value: int, constraint: str
) -> None:
    with pytest.raises(IntegrityError) as caught:
        await _insert_document(db_session, **{column: value})
    assert constraint in _violated(caught.value)


async def test_zero_size_and_version_one_are_fine(db_session: AsyncSession) -> None:
    await _insert_document(db_session, size_bytes=0, version=1)


async def test_stage_run_checks(db_session: AsyncSession) -> None:
    document_id = await _insert_document(db_session)
    with pytest.raises(IntegrityError) as caught:
        async with db_session.begin_nested():
            await _insert_stage_run(db_session, document_id, attempt=0)
    assert "attempt_positive" in _violated(caught.value)
    with pytest.raises(IntegrityError) as caught:
        await _insert_stage_run(
            db_session,
            document_id,
            started_at=T01,
            finished_at=T00,
        )
    assert "finished_after_started" in _violated(caught.value)


async def test_stage_run_with_equal_timestamps_is_fine(db_session: AsyncSession) -> None:
    document_id = await _insert_document(db_session)
    await _insert_stage_run(db_session, document_id, started_at=T00, finished_at=T00)


async def test_outbox_attempts_cannot_be_negative(db_session: AsyncSession) -> None:
    with pytest.raises(IntegrityError) as caught:
        await db_session.execute(
            text(
                "INSERT INTO outbox (exchange, routing_key, payload, attempts) "
                "VALUES ('pipeline', 'stage.text', '{}', -1)"
            )
        )
    assert "attempts_not_negative" in _violated(caught.value)


async def test_sha256_is_unique(db_session: AsyncSession) -> None:
    sha = _sha()
    await _insert_document(db_session, sha256=sha)
    with pytest.raises(IntegrityError) as caught:
        await _insert_document(db_session, sha256=sha)
    assert "uq_documents_sha256" in _violated(caught.value)


async def test_sha256_longer_than_64_characters_is_refused(db_session: AsyncSession) -> None:
    with pytest.raises(DBAPIError):
        await _insert_document(db_session, sha256="a" * 65)


async def test_not_null_columns_are_enforced(db_session: AsyncSession) -> None:
    for column in ("original_filename", "stored_path", "content_type", "reference_date"):
        with pytest.raises(IntegrityError) as caught:
            async with db_session.begin_nested():
                await _insert_document(db_session, **{column: None})
        assert "not-null" in _violated(caught.value) or "null value" in _violated(caught.value)


async def test_server_defaults(db_session: AsyncSession) -> None:
    document_id = await _insert_document(db_session)
    row = (
        await db_session.execute(
            text(
                "SELECT status, version, failed_stage, created_at IS NOT NULL, "
                "updated_at IS NOT NULL FROM documents WHERE id = :id"
            ),
            {"id": document_id},
        )
    ).one()
    assert tuple(row) == ("RECEIVED", 1, None, True, True)

    await db_session.execute(
        text("INSERT INTO outbox (exchange, routing_key, payload) VALUES ('pipeline', 'k', '{}')")
    )
    outbox = (
        await db_session.execute(
            text("SELECT headers, attempts, published_at, last_error FROM outbox")
        )
    ).one()
    assert tuple(outbox) == ({}, 0, None, None)

    await _insert_finding(db_session, document_id)
    params = (await db_session.execute(text("SELECT params FROM validation_results"))).scalar_one()
    assert params == {}


async def test_identity_columns_are_generated_always(db_session: AsyncSession) -> None:
    with pytest.raises(DBAPIError):
        await db_session.execute(
            text(
                "INSERT INTO outbox (id, exchange, routing_key, payload) "
                "VALUES (5, 'pipeline', 'k', '{}')"
            )
        )


# ----------------------------------------------------------------------- foreign keys


async def test_deleting_a_document_cascades_to_runs_and_findings_but_not_the_outbox(
    db_session: AsyncSession,
) -> None:
    document_id = await _insert_document(db_session)
    other_id = await _insert_document(db_session)
    for owner in (document_id, other_id):
        await _insert_stage_run(db_session, owner)
        await _insert_finding(db_session, owner)
    await db_session.execute(
        text("INSERT INTO outbox (exchange, routing_key, payload) VALUES ('pipeline', 'k', '{}')")
    )

    await db_session.execute(text("DELETE FROM documents WHERE id = :id"), {"id": document_id})

    for table in ("stage_runs", "validation_results"):
        remaining = (
            await db_session.execute(
                text(f"SELECT array_agg(document_id) FROM {table}")  # noqa: S608
            )
        ).scalar_one()
        assert remaining == [other_id]
    assert (await db_session.execute(text("SELECT count(*) FROM outbox"))).scalar_one() == 1


async def test_children_need_an_existing_document(db_session: AsyncSession) -> None:
    ghost = uuid.uuid4()
    with pytest.raises(IntegrityError) as caught:
        async with db_session.begin_nested():
            await _insert_stage_run(db_session, ghost)
    assert "fk_stage_runs_document_id_documents" in _violated(caught.value)
    with pytest.raises(IntegrityError) as caught:
        await _insert_finding(db_session, ghost)
    assert "fk_validation_results_document_id_documents" in _violated(caught.value)


async def test_reviewer_must_exist_and_deleting_the_user_keeps_the_document(
    db_session: AsyncSession,
) -> None:
    with pytest.raises(IntegrityError) as caught:
        async with db_session.begin_nested():
            await _insert_document(db_session, reviewer_id=uuid.uuid4())
    assert "fk_documents_reviewer_id_users" in _violated(caught.value)

    user_id = (
        await db_session.execute(
            text(
                "INSERT INTO users (email, password_hash, role, display_name) "
                "VALUES ('a@example.com', 'x', 'admin', 'A') RETURNING id"
            )
        )
    ).scalar_one()
    document_id = await _insert_document(db_session, reviewer_id=user_id)
    await db_session.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})
    reviewer = (
        await db_session.execute(
            text("SELECT reviewer_id FROM documents WHERE id = :id"), {"id": document_id}
        )
    ).scalar_one()
    assert reviewer is None


# ----------------------------------------------------------------------- outbox index


async def test_the_outbox_index_is_partial_on_unpublished_rows(db_session: AsyncSession) -> None:
    definition = (
        await db_session.execute(
            text(
                "SELECT indexdef FROM pg_indexes "
                "WHERE tablename = 'outbox' AND indexname = 'ix_outbox_unpublished'"
            )
        )
    ).scalar_one()
    assert "(id)" in definition
    assert "WHERE (published_at IS NULL)" in definition


async def _plan(session: AsyncSession, query: str) -> str:
    rows = (await session.execute(text(f"EXPLAIN {query}"))).scalars().all()
    return "\n".join(rows)


async def test_the_relay_query_uses_the_partial_index(db_session: AsyncSession) -> None:
    await db_session.execute(
        text(
            "INSERT INTO outbox (exchange, routing_key, payload, published_at) "
            "SELECT 'pipeline', 'stage.text', '{}', now() FROM generate_series(1, 5000)"
        )
    )
    await db_session.execute(
        text(
            "INSERT INTO outbox (exchange, routing_key, payload) "
            "SELECT 'pipeline', 'stage.text', '{}' FROM generate_series(1, 3)"
        )
    )
    await db_session.execute(text("ANALYZE outbox"))
    relay_query = (
        "SELECT id FROM outbox WHERE published_at IS NULL ORDER BY id LIMIT 100 "
        "FOR UPDATE SKIP LOCKED"
    )
    assert "ix_outbox_unpublished" in await _plan(db_session, relay_query)

    # the index cannot answer a query that also needs published rows
    await db_session.execute(text("SET LOCAL enable_seqscan = off"))
    other = await _plan(db_session, "SELECT id FROM outbox WHERE published_at IS NOT NULL")
    assert "ix_outbox_unpublished" not in other

    ids = (await db_session.execute(text(relay_query))).scalars().all()
    assert ids == sorted(ids)
    assert len(ids) == 3


# ----------------------------------------------------------------- ORM round trip


async def test_snapshot_of_a_row_read_back_from_the_database(db_session: AsyncSession) -> None:
    document = Document(
        sha256=_sha(),
        original_filename="f.pdf",
        stored_path="documents/00/x.pdf",
        content_type="application/pdf",
        size_bytes=7,
        reference_date=date(2026, 11, 23),
        extracted={"a": [1, 2, {"b": None}]},
    )
    db_session.add(document)
    await db_session.flush()
    await db_session.refresh(document)

    snapshot = DocumentSnapshot.from_model(document)
    assert snapshot.status is DocumentStatus.RECEIVED
    assert snapshot.version == 1
    assert snapshot.created_at is not None
    assert snapshot.extracted == {"a": [1, 2, {"b": None}]}
    assert snapshot.final is None


# ------------------------------------------------------------------------ migrations

PIPELINE_TABLES = {"documents", "stage_runs", "validation_results", "outbox"}

_OBJECTS = """
SELECT 'relation', c.relname || ':' || c.relkind::text FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public'
UNION ALL
SELECT 'constraint', conname FROM pg_constraint c
  JOIN pg_namespace n ON n.oid = c.connamespace WHERE n.nspname = 'public'
UNION ALL
SELECT 'type', t.typname FROM pg_type t
  JOIN pg_namespace n ON n.oid = t.typnamespace
  WHERE n.nspname = 'public' AND t.typtype IN ('e', 'd')
"""


async def _objects(settings: Settings) -> set[tuple[str, str]]:
    engine = create_engine(settings)
    try:
        async with engine.connect() as connection:
            rows = (await connection.execute(text(_OBJECTS))).all()
    finally:
        await engine.dispose()
    return {(kind, name) for kind, name in rows if not name.startswith("pg_")}


async def test_downgrade_to_0001_removes_every_pipeline_object_and_reupgrade_restores_them(
    migrated_database: Settings, alembic: Alembic
) -> None:
    at_head = await _objects(migrated_database)
    assert {name.split(":")[0] for kind, name in at_head if kind == "relation"} >= PIPELINE_TABLES
    assert ("constraint", "uq_documents_sha256") in at_head
    assert ("relation", "ix_outbox_unpublished:i") in at_head

    result = alembic(migrated_database, "downgrade", "0001")
    assert result.returncode == 0, result.stderr
    at_0001 = await _objects(migrated_database)
    leftovers = {
        (kind, name)
        for kind, name in at_0001
        if any(table in name for table in PIPELINE_TABLES) or "ix_outbox" in name
    }
    assert not leftovers
    assert ("relation", "users:r") in at_0001  # 0001 stays intact
    # outbox/stage_runs/validation_results use identity columns: their sequences are gone too
    assert not {o for o in at_0001 if o[1].endswith(":S") and "outbox" in o[1]}

    result = alembic(migrated_database, "upgrade", "head")
    assert result.returncode == 0, result.stderr
    assert await _objects(migrated_database) == at_head


async def test_downgrade_to_base_leaves_nothing_but_the_version_table(
    migrated_database: Settings, alembic: Alembic
) -> None:
    result = alembic(migrated_database, "downgrade", "base")
    assert result.returncode == 0, result.stderr
    names = {name for _kind, name in await _objects(migrated_database)}
    assert names
    assert all(name.startswith(("alembic_version", "pk_alembic_version")) for name in names), names


async def test_upgrade_works_on_a_database_with_existing_users(
    empty_database: Settings, alembic: Alembic
) -> None:
    assert alembic(empty_database, "upgrade", "0001").returncode == 0
    engine = create_engine(empty_database)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO users (email, password_hash, role, display_name) "
                    "VALUES ('a@example.com', 'x', 'admin', 'A')"
                )
            )
    finally:
        await engine.dispose()
    result = alembic(empty_database, "upgrade", "head")
    assert result.returncode == 0, result.stderr
    assert alembic(empty_database, "check").returncode == 0
