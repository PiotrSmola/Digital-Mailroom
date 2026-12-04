"""Helpers for the REST document endpoint tests (no tests here).

Each test gets the real application on a migrated scratch database (the PostgreSQL of
compose.test.yaml), a temporary DATA_DIR, three users (an admin and reviewers of
accounting and trainee_office) with bearer tokens, and helpers to add documents and read
back rows and outbox messages.
"""

import copy
import hashlib
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import httpx
from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digital_mailroom.api.app import create_app
from digital_mailroom.api.auth import AUTH_COOKIE_NAME, hash_password, issue_token
from digital_mailroom.api.schemas import camel_keys
from digital_mailroom.config import Settings
from digital_mailroom.db.models import (
    Department,
    Document,
    Export,
    ExportStatus,
    OutboxMessage,
    User,
    UserRole,
    ValidationResult,
)
from digital_mailroom.db.session import create_engine, create_session_factory
from digital_mailroom.domain.document import ContentKind, DocType, FindingTarget
from digital_mailroom.domain.organization import ORGANIZATION_NIP
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.pipeline.contracts import stored_path_for

ALLOWED_ORIGIN: Final = "http://localhost:8080"
SELLER_NIP: Final = "5260250274"  # passes the NIP checksum
REFERENCE_DATE: Final = date(2026, 11, 25)
_PASSWORD_HASH: Final = hash_password("rest-test-password")

# A plain invoice every rule accepts, as extraction stores it (snake_case JSON).
VALID_INVOICE: Final[dict[str, Any]] = {
    "number": "FV/1/2026",
    "issue_date": "2026-11-20",
    "sale_date": "2026-11-20",
    "place_of_issue": None,
    "currency": "PLN",
    "seller": {
        "name": "Dostawca Sp. z o.o.",
        "nip": SELLER_NIP,
        "address_line1": "ul. Prosta 1",
        "address_line2": "00-001 Warszawa",
        "country_code": "PL",
    },
    "buyer": {
        "name": "Centrum Szkoleń Zawodowych Wektra",
        "nip": ORGANIZATION_NIP,
        "address_line1": "ul. Wektorowa 12",
        "address_line2": "90-361 Łódź",
        "country_code": "PL",
    },
    "lines": [
        {
            "position": 1,
            "name": "Szkolenie BHP",
            "unit": "szt.",
            "quantity": "2",
            "unit_net_price": "100.00",
            "net_value": "200.00",
            "vat_rate": "23",
        }
    ],
    "rate_totals": [{"rate": "23", "net": "200.00", "vat": "46.00"}],
    "total_net": "200.00",
    "total_vat": "46.00",
    "total_gross": "246.00",
    "payment": {
        "due_date": "2026-12-04",
        "form": None,
        "bank_account": None,
        "paid": False,
        "payment_date": None,
    },
    "exemption_basis": None,
}


def invoice(**changes: Any) -> dict[str, Any]:
    """A deep copy of `VALID_INVOICE` with top-level `changes`."""
    data = copy.deepcopy(VALID_INVOICE)
    data.update(changes)
    return data


def invoice_input(data: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The invoice as the API takes it (`InvoiceInput`, camelCase keys)."""
    converted = camel_keys(copy.deepcopy(dict(data if data is not None else VALID_INVOICE)))
    assert isinstance(converted, dict)
    return converted


@dataclass(frozen=True)
class ApiUser:
    id: uuid.UUID
    role: UserRole
    department: Department | None
    token: str

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


@dataclass
class RestEnv:
    settings: Settings
    app: FastAPI
    http: httpx.AsyncClient
    factory: async_sessionmaker[AsyncSession]
    admin: ApiUser
    accounting: ApiUser
    trainee: ApiUser

    @property
    def data_dir(self) -> Path:
        return self.settings.data_dir

    async def add_document(
        self, *, content: bytes | None = None, extension: str = ".xml", **values: Any
    ) -> uuid.UUID:
        """Insert a document (and its file when `content` is given); returns its id."""
        body = content if content is not None else uuid.uuid4().bytes
        digest = hashlib.sha256(body).hexdigest()
        stored_path = stored_path_for(digest, extension)
        if content is not None:
            target = self.data_dir / stored_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        fields: dict[str, Any] = {
            "sha256": digest,
            "original_filename": f"document{extension}",
            "stored_path": stored_path,
            "content_type": "application/xml",
            "size_bytes": len(body),
            "status": DocumentStatus.NEEDS_REVIEW,
            "reference_date": REFERENCE_DATE,
            "content_kind": ContentKind.XML,
            "doc_type": DocType.INVOICE,
            "department": Department.ACCOUNTING,
            "extracted": copy.deepcopy(VALID_INVOICE),
        }
        fields.update(values)
        async with self.factory() as session, session.begin():
            document = Document(**fields)
            session.add(document)
            await session.flush()
            return document.id

    async def add_refused_export(
        self, *, http_status: int = 422, error: str = "the receiver refused it", **values: Any
    ) -> uuid.UUID:
        """A FAILED invoice whose export the receiver refused with `http_status`."""
        document_id = await self.add_document(
            status=DocumentStatus.FAILED,
            failed_stage=Stage.EXPORT,
            last_error_code="webhook_rejected",
            last_error=error,
            final=copy.deepcopy(VALID_INVOICE),
            **values,
        )
        async with self.factory() as session, session.begin():
            session.add(
                Export(
                    document_id=document_id,
                    delivery_id=uuid.uuid4(),
                    status=ExportStatus.FAILED,
                    http_status=http_status,
                    attempts=1,
                    last_error_code="webhook_rejected",
                    last_error=error,
                )
            )
        return document_id

    async def add_user(self, role: UserRole, department: Department | None) -> "ApiUser":
        return await _add_user(self.factory, self.settings, role, department)

    async def age(self, document_id: uuid.UUID, minutes: float) -> None:
        """Set `updated_at` to `minutes` ago (a stuck document)."""
        moment = datetime.now(UTC) - timedelta(minutes=minutes)
        async with self.factory() as session, session.begin():
            await session.execute(
                update(Document).where(Document.id == document_id).values(updated_at=moment)
            )

    async def document(self, document_id: uuid.UUID) -> Document:
        async with self.factory() as session:
            return await session.get_one(Document, document_id)

    async def outbox(self) -> list[OutboxMessage]:
        async with self.factory() as session:
            return list(await session.scalars(select(OutboxMessage).order_by(OutboxMessage.id)))

    async def findings(
        self, document_id: uuid.UUID, target: FindingTarget | None = None
    ) -> list[ValidationResult]:
        statement = select(ValidationResult).where(ValidationResult.document_id == document_id)
        if target is not None:
            statement = statement.where(ValidationResult.target == target)
        async with self.factory() as session:
            return list(await session.scalars(statement.order_by(ValidationResult.id)))

    async def add_findings(
        self, document_id: uuid.UUID, *rows: Mapping[str, Any], target: FindingTarget
    ) -> None:
        async with self.factory() as session, session.begin():
            session.add_all(
                ValidationResult(
                    document_id=document_id,
                    target=target,
                    stage=row.get("stage", Stage.VALIDATE),
                    code=row["code"],
                    passed=row.get("passed", False),
                    field=row.get("field"),
                )
                for row in rows
            )

    def cookie_client(self, user: ApiUser) -> httpx.AsyncClient:
        """A client that authenticates with the session cookie (as the panel does)."""
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://testserver",
            cookies={AUTH_COOKIE_NAME: user.token},
            headers={"Origin": ALLOWED_ORIGIN},
        )


async def _add_user(
    factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    role: UserRole,
    department: Department | None,
) -> ApiUser:
    async with factory() as session, session.begin():
        user = User(
            email=f"{uuid.uuid4().hex[:10]}@wektra.example",
            password_hash=_PASSWORD_HASH,
            role=role,
            department=department,
            display_name=f"{role.value} {department.value if department else ''}".strip(),
        )
        session.add(user)
        await session.flush()
        user_id = user.id
    return ApiUser(
        id=user_id, role=role, department=department, token=issue_token(user_id, settings)
    )


@asynccontextmanager
async def rest_env(migrated_database: Settings, tmp_path: Path) -> AsyncIterator[RestEnv]:
    settings = migrated_database.model_copy(update={"data_dir": tmp_path})
    application = create_app(settings)
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    try:
        admin = await _add_user(factory, settings, UserRole.ADMIN, None)
        accounting = await _add_user(factory, settings, UserRole.REVIEWER, Department.ACCOUNTING)
        trainee = await _add_user(factory, settings, UserRole.REVIEWER, Department.TRAINEE_OFFICE)
        async with application.router.lifespan_context(application):
            transport = httpx.ASGITransport(app=application)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
                yield RestEnv(
                    settings=settings,
                    app=application,
                    http=http,
                    factory=factory,
                    admin=admin,
                    accounting=accounting,
                    trainee=trainee,
                )
    finally:
        await engine.dispose()
