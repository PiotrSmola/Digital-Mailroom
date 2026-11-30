"""Department scope in SQL and in memory, `require_admin`, and the stage-4 schema changes."""

import itertools
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import APIRouter
from sqlalchemy import func, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digital_mailroom.api.app import create_app
from digital_mailroom.api.auth import CurrentUser, issue_token
from digital_mailroom.api.deps import AdminDep
from digital_mailroom.api.scope import can_see, can_see_values, scope_documents
from digital_mailroom.config import Settings
from digital_mailroom.db.models import (
    Department,
    Document,
    OutboxMessage,
    User,
    UserRole,
    ValidationResult,
    invoice_number,
    invoice_seller_nip,
)
from digital_mailroom.db.session import create_engine, create_session_factory
from digital_mailroom.domain.document import DocType, FindingTarget
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.messaging.messages import DocumentEvent, StageMessage
from digital_mailroom.pipeline.contracts import (
    Advance,
    DocumentSnapshot,
    Finding,
    StageContext,
    StageResult,
)
from digital_mailroom.pipeline.runner import DatabaseLookups, Disposition, StageRunner

MakeUser = Callable[..., Awaitable[CurrentUser]]
Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
async def factory(migrated_database: Settings) -> AsyncIterator[Factory]:
    engine = create_engine(migrated_database)
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


async def _add_document(factory: Factory, **values: Any) -> uuid.UUID:
    fields: dict[str, Any] = {
        "sha256": uuid.uuid4().hex * 2,
        "original_filename": "x.pdf",
        "stored_path": "documents/00/x.pdf",
        "content_type": "application/pdf",
        "size_bytes": 10,
        "reference_date": date(2026, 11, 28),
    }
    fields.update(values)
    async with factory() as session, session.begin():
        document = Document(**fields)
        session.add(document)
        await session.flush()
        return document.id


# -------------------------------------------------------------------------- scope


async def test_scope_documents_and_can_see_agree_on_every_combination(
    factory: Factory, make_user: MakeUser
) -> None:
    admin = await make_user(role=UserRole.ADMIN)
    reviewers = [
        await make_user(role=UserRole.REVIEWER, department=department) for department in Department
    ]
    uploaders: list[uuid.UUID | None] = [None, admin.id, *(r.id for r in reviewers)]
    departments: list[Department | None] = [None, *Department]
    combos = list(itertools.product(departments, uploaders))
    ids = {
        await _add_document(factory, department=department, uploaded_by=uploader): (
            department,
            uploader,
        )
        for department, uploader in combos
    }

    for user in (admin, *reviewers):
        async with factory() as session:
            visible = set(await session.scalars(scope_documents(select(Document.id), user)))
            documents = list(await session.scalars(select(Document)))
        expected = {
            document_id
            for document_id, (department, uploader) in ids.items()
            if can_see_values(department, uploader, user)
        }
        assert visible == expected, user
        assert {d.id for d in documents if can_see(d, user)} == expected

    # The rule itself, spelled out for the accounting reviewer.
    accounting = reviewers[list(Department).index(Department.ACCOUNTING)]
    async with factory() as session:
        seen = set(await session.scalars(scope_documents(select(Document.id), accounting)))
    assert {ids[d] for d in seen} == {
        *((Department.ACCOUNTING, uploader) for uploader in uploaders),
        (None, accounting.id),
    }
    # Department-less documents that nobody (or another user) uploaded: admins only.
    assert (None, None) not in {ids[d] for d in seen}


async def test_scope_works_on_aggregate_queries(factory: Factory, make_user: MakeUser) -> None:
    reviewer = await make_user(role=UserRole.REVIEWER, department=Department.TRAINEE_OFFICE)
    await _add_document(factory, department=Department.TRAINEE_OFFICE)
    await _add_document(factory, department=Department.ACCOUNTING)
    await _add_document(factory, department=None, uploaded_by=reviewer.id)

    statement = scope_documents(
        select(Document.status, func.count()).group_by(Document.status), reviewer
    )
    async with factory() as session:
        rows = (await session.execute(statement)).all()

    assert [(row[0], row[1]) for row in rows] == [(DocumentStatus.RECEIVED, 2)]


async def test_require_admin(migrated_database: Settings, make_user: MakeUser) -> None:
    probe = APIRouter()

    @probe.get("/api/test-probe/admin")
    async def admin_only(user: AdminDep) -> dict[str, str]:
        return {"id": str(user.id)}

    admin = await make_user(role=UserRole.ADMIN)
    reviewer = await make_user(role=UserRole.REVIEWER, department=Department.ACCOUNTING)
    application = create_app(migrated_database)
    application.include_router(probe)
    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:

            async def call(user: CurrentUser) -> httpx.Response:
                token = issue_token(user.id, migrated_database)
                return await http.get(
                    "/api/test-probe/admin", headers={"Authorization": f"Bearer {token}"}
                )

            allowed = await call(admin)
            refused = await call(reviewer)

    assert (allowed.status_code, allowed.json()) == (200, {"id": str(admin.id)})
    assert (refused.status_code, refused.json()) == (403, {"code": "forbidden"})


# ------------------------------------------------------------------------- upload


async def test_an_upload_records_the_uploader_in_the_row_and_the_event(
    migrated_database: Settings, tmp_path: Path, make_user: MakeUser, factory: Factory
) -> None:
    reviewer = await make_user(role=UserRole.REVIEWER, department=Department.ACCOUNTING)
    settings = migrated_database.model_copy(update={"data_dir": tmp_path})
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
            response = await http.post(
                "/api/documents",
                files={"file": ("a.pdf", b"%PDF-1.4 " + uuid.uuid4().bytes, "application/pdf")},
                headers={"Authorization": f"Bearer {issue_token(reviewer.id, settings)}"},
            )

    assert response.status_code == 202
    document_id = uuid.UUID(response.json()["id"])
    async with factory() as session:
        document = await session.get(Document, document_id)
        outbox = list(await session.scalars(select(OutboxMessage).order_by(OutboxMessage.id)))
    assert document is not None
    assert document.uploaded_by == reviewer.id
    assert document.page_count is None
    events = [
        DocumentEvent.model_validate(row.payload) for row in outbox if row.exchange == "events"
    ]
    [event] = events
    assert (event.version, event.uploaded_by, event.previous_department) == (1, reviewer.id, None)
    # The reviewer may see the new, department-less document.
    assert can_see(document, reviewer)


# ------------------------------------------------------------------------- schema


async def test_deleting_the_uploader_keeps_the_document(
    factory: Factory, make_user: MakeUser
) -> None:
    user = await make_user(role=UserRole.REVIEWER, department=Department.ACCOUNTING)
    document_id = await _add_document(factory, uploaded_by=user.id)

    async with factory() as session, session.begin():
        row = await session.get(User, user.id)
        assert row is not None
        await session.delete(row)
    async with factory() as session:
        document = await session.get(Document, document_id)

    assert document is not None and document.uploaded_by is None


async def test_page_count_cannot_be_negative(factory: Factory) -> None:
    with pytest.raises(IntegrityError, match="ck_documents_page_count_not_negative"):
        await _add_document(factory, page_count=-1)


async def test_finding_target_defaults_to_extracted_and_is_checked(factory: Factory) -> None:
    document_id = await _add_document(factory)
    async with factory() as session, session.begin():
        await session.execute(
            text(
                "INSERT INTO validation_results (document_id, stage, code, passed) "
                "VALUES (:id, 'validate', 'totals', true)"
            ),
            {"id": document_id},
        )
    async with factory() as session:
        [row] = await session.scalars(select(ValidationResult))
    assert row.target is FindingTarget.EXTRACTED

    with pytest.raises(IntegrityError, match="ck_validation_results_target"):
        async with factory() as session, session.begin():
            await session.execute(
                text(
                    "INSERT INTO validation_results (document_id, stage, code, passed, target) "
                    "VALUES (:id, 'validate', 'totals', true, 'draft')"
                ),
                {"id": document_id},
            )


async def _plan(session: AsyncSession, sql: str, **params: Any) -> str:
    await session.execute(text("SET LOCAL enable_seqscan = off"))
    rows = await session.execute(text(f"EXPLAIN {sql}"), params)
    return "\n".join(row[0] for row in rows)


async def test_the_indexes_serve_the_reviewer_inbox_and_the_duplicate_lookup(
    factory: Factory,
) -> None:
    async with factory() as session, session.begin():
        inbox = await _plan(
            session,
            "SELECT id FROM documents WHERE department = 'accounting' "
            "AND status = 'NEEDS_REVIEW' ORDER BY created_at DESC LIMIT 20",
        )
        own = await _plan(
            session,
            "SELECT id FROM documents WHERE department IS NULL AND uploaded_by = :u",
            u=uuid.uuid4(),
        )
    assert "ix_documents_department_status_created_at" in inbox
    assert "ix_documents_uploaded_by_no_department" in own

    # The duplicate rule's expressions (the runner's query uses the same helpers) compile
    # with literal keys, so even a generic plan matches the expression index.
    lookup = select(Document.id).where(
        Document.doc_type == DocType.INVOICE,
        Document.status != DocumentStatus.REJECTED,
        invoice_seller_nip() == "5260250274",
        invoice_number() == "FV/1",
    )
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    sql = str(lookup.compile(dialect=dialect, compile_kwargs={"literal_binds": True}))
    assert "-> 'seller' ->> 'nip'" in sql
    async with factory() as session, session.begin():
        duplicates = await _plan(session, sql)
    assert "ix_documents_invoice_duplicate_key" in duplicates


async def test_the_duplicate_lookup_still_finds_final_and_extracted_data(
    factory: Factory,
) -> None:
    data = {"number": "FV/7", "seller": {"nip": "5260250274"}}
    extracted = await _add_document(factory, doc_type=DocType.INVOICE, extracted=data)
    final = await _add_document(
        factory, doc_type=DocType.INVOICE, extracted={"number": "x"}, final=data
    )
    await _add_document(
        factory, doc_type=DocType.INVOICE, extracted=data, status=DocumentStatus.REJECTED
    )

    found = await DatabaseLookups(factory).invoice_duplicates(
        seller_nip="5260250274", number="FV/7", exclude=uuid.uuid4()
    )

    assert set(found) == {extracted, final}


# ------------------------------------------------------------- runner and targets


async def test_the_runner_replaces_only_extracted_findings(
    factory: Factory, migrated_database: Settings
) -> None:
    document_id = await _add_document(
        factory,
        status=DocumentStatus.EXTRACTED,
        doc_type=DocType.INVOICE,
        department=Department.ACCOUNTING,
        extracted={"number": "FV/1"},
    )
    async with factory() as session, session.begin():
        session.add_all(
            [
                ValidationResult(
                    document_id=document_id, stage=Stage.VALIDATE, code="old", passed=False
                ),
                ValidationResult(
                    document_id=document_id,
                    stage=Stage.VALIDATE,
                    code="kept_final",
                    passed=True,
                    target=FindingTarget.FINAL,
                ),
            ]
        )

    async def handler(ctx: StageContext, document: DocumentSnapshot) -> StageResult:
        return Advance(DocumentStatus.NEEDS_REVIEW, findings=(Finding(code="new", passed=True),))

    runner = StageRunner(
        settings=migrated_database,
        session_factory=factory,
        handlers={Stage.VALIDATE: handler},
        requeue_delay=0,
    )
    message = StageMessage(
        document_id=document_id, stage=Stage.VALIDATE, correlation_id=uuid.uuid4(), version=1
    )
    assert await runner.process(Stage.VALIDATE, message.to_json_bytes()) is Disposition.ACK

    async with factory() as session:
        rows = list(
            await session.scalars(
                select(ValidationResult).where(ValidationResult.document_id == document_id)
            )
        )
    assert sorted((row.target, row.code) for row in rows) == [
        (FindingTarget.EXTRACTED, "new"),
        (FindingTarget.FINAL, "kept_final"),
    ]
