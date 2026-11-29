"""Helpers for the GraphQL tests (no tests here).

`gql_env` gives each test the real application on a migrated scratch database (the
PostgreSQL of compose.test.yaml), three users with bearer tokens (an admin, a reviewer of
accounting and one of trainee_office), helpers that insert documents, findings and stage
runs directly, and `query()` for `POST /graphql`.
"""

import hashlib
import uuid
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digital_mailroom.api.app import create_app
from digital_mailroom.api.auth import hash_password, issue_token
from digital_mailroom.config import Settings
from digital_mailroom.db.models import (
    Department,
    Document,
    StageRun,
    User,
    UserRole,
    ValidationResult,
)
from digital_mailroom.db.session import create_session_factory
from digital_mailroom.domain.document import ContentKind, DocType, FieldState, FindingTarget
from digital_mailroom.domain.organization import ORGANIZATION_NIP
from digital_mailroom.domain.status import DocumentStatus, Stage, StageOutcome
from digital_mailroom.pipeline.contracts import FIELD_STATE, stored_path_for

SELLER_NIP: Final = "5260250274"
_PASSWORD_HASH: Final = hash_password("graphql-test-password")
# A fixed "long ago" so processing documents are stuck unless a test says otherwise.
BASE_TIME: Final = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)

INVOICE: Final[dict[str, Any]] = {
    "number": "FV/7/2026",
    "issue_date": "2026-11-18",
    "sale_date": "2026-11-17",
    "place_of_issue": "Warszawa",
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
        "address_line2": None,
        "country_code": "PL",
    },
    "lines": [
        {
            "position": 1,
            "name": "Szkolenie BHP",
            "unit": None,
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
        "due_date": "2026-12-02",
        "form": "6",
        "bank_account": "61109010140000071219812874",
        "paid": False,
        "payment_date": None,
    },
    "exemption_basis": None,
}


def invoice(**changes: Any) -> dict[str, Any]:
    data = {**INVOICE, **changes}
    data["seller"] = {**INVOICE["seller"], **changes.get("seller", {})}
    return data


@dataclass(frozen=True)
class GqlUser:
    id: uuid.UUID
    token: str
    role: UserRole
    department: Department | None

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


@dataclass
class GqlEnv:
    app: FastAPI
    client: httpx.AsyncClient
    settings: Settings
    sessions: async_sessionmaker[AsyncSession]
    admin: GqlUser
    accounting: GqlUser
    trainee_office: GqlUser
    _counter: list[int] = field(default_factory=lambda: [0])

    # --------------------------------------------------------------------- requests

    async def post(
        self, user: GqlUser | None, query: str, variables: Mapping[str, Any] | None = None
    ) -> httpx.Response:
        body: dict[str, Any] = {"query": query}
        if variables is not None:
            body["variables"] = dict(variables)
        headers = user.headers if user is not None else {}
        return await self.client.post("/graphql", json=body, headers=headers)

    async def query(
        self, user: GqlUser, query: str, variables: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        """`data` of a request that must succeed without errors."""
        response = await self.post(user, query, variables)
        assert response.status_code == 200, response.text
        payload = response.json()
        assert "errors" not in payload, payload["errors"]
        data: dict[str, Any] = payload["data"]
        return data

    async def errors(
        self, user: GqlUser, query: str, variables: Mapping[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """`errors` of a request that must fail inside GraphQL (HTTP 200)."""
        response = await self.post(user, query, variables)
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload.get("errors"), payload
        errors: list[dict[str, Any]] = payload["errors"]
        return errors

    # ----------------------------------------------------------------------- rows

    async def add_document(self, **values: Any) -> Document:
        """Insert a document; `values` override the defaults (an accounting invoice)."""
        self._counter[0] += 1
        n = self._counter[0]
        sha = hashlib.sha256(f"graphql-{n}-{uuid.uuid4()}".encode()).hexdigest()
        created_at = values.pop("created_at", BASE_TIME + timedelta(minutes=n))
        status = values.pop("status", DocumentStatus.NEEDS_REVIEW)
        defaults: dict[str, Any] = {
            "sha256": sha,
            "original_filename": f"invoice-{n:03d}.pdf",
            "stored_path": stored_path_for(sha, ".pdf"),
            "content_type": "application/pdf",
            "size_bytes": 1000 + n,
            "content_kind": ContentKind.TEXT,
            "doc_type": DocType.INVOICE,
            "department": Department.ACCOUNTING,
            "status": status,
            "failed_stage": Stage.EXTRACT if status is DocumentStatus.FAILED else None,
            "extracted": invoice(number=f"FV/{n}/2026"),
            "reference_date": created_at.date(),
            "created_at": created_at,
            "updated_at": created_at,
            "source_text": "text " * 10,
        }
        defaults.update(values)
        document = Document(**defaults)
        async with self.sessions() as session:
            session.add(document)
            await session.commit()
        return document

    async def add_results(self, document_id: uuid.UUID, *rows: Mapping[str, Any]) -> None:
        async with self.sessions() as session:
            for row in rows:
                values = {
                    "stage": Stage.VALIDATE,
                    "kind": None,
                    "field": None,
                    "params": {},
                    "field_state": None,
                    "target": FindingTarget.EXTRACTED,
                    **row,
                }
                session.add(ValidationResult(document_id=document_id, **values))
            await session.commit()

    async def add_runs(self, document_id: uuid.UUID, *runs: Mapping[str, Any]) -> None:
        async with self.sessions() as session:
            for run in runs:
                started = run.get("started_at", BASE_TIME)
                values = {
                    "stage": Stage.TEXT,
                    "attempt": 1,
                    "outcome": StageOutcome.OK,
                    "started_at": started,
                    "finished_at": started + timedelta(milliseconds=250),
                    "correlation_id": uuid.uuid4(),
                    **run,
                }
                session.add(StageRun(document_id=document_id, **values))
            await session.commit()

    @contextmanager
    def count_statements(self) -> Iterator[list[str]]:
        """Collect every SQL statement the application's engine runs inside the block."""
        statements: list[str] = []
        engine = self.app.state.engine.sync_engine

        def before(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", before)
        try:
            yield statements
        finally:
            event.remove(engine, "before_cursor_execute", before)


def field_state_row(path: str, state: FieldState, **params: Any) -> dict[str, Any]:
    return {
        "code": FIELD_STATE,
        "field": path,
        "passed": state is FieldState.CONFIRMED,
        "field_state": state,
        "params": params,
    }


async def _add_user(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    role: UserRole,
    department: Department | None,
    name: str,
) -> GqlUser:
    user_id = uuid.uuid4()
    async with sessions() as session:
        session.add(
            User(
                id=user_id,
                email=f"{name}-{user_id.hex[:8]}@wektra.example",
                password_hash=_PASSWORD_HASH,
                role=role,
                department=department,
                display_name=name.replace("-", " ").title(),
            )
        )
        await session.commit()
    return GqlUser(user_id, issue_token(user_id, settings), role, department)


@asynccontextmanager
async def graphql_environment(settings: Settings, tmp_path: Path) -> AsyncIterator[GqlEnv]:
    app_settings = settings.model_copy(update={"data_dir": tmp_path})
    app = create_app(app_settings)
    async with app.router.lifespan_context(app):
        sessions = create_session_factory(app.state.engine)
        admin = await _add_user(sessions, app_settings, UserRole.ADMIN, None, "admin")
        accounting = await _add_user(
            sessions, app_settings, UserRole.REVIEWER, Department.ACCOUNTING, "anna-nowak"
        )
        trainee_office = await _add_user(
            sessions, app_settings, UserRole.REVIEWER, Department.TRAINEE_OFFICE, "jan-kowal"
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield GqlEnv(
                app=app,
                client=client,
                settings=app_settings,
                sessions=sessions,
                admin=admin,
                accounting=accounting,
                trainee_office=trainee_office,
            )


@pytest.fixture
async def gql_env(migrated_database: Settings, tmp_path: Path) -> AsyncIterator[GqlEnv]:
    async with graphql_environment(migrated_database, tmp_path) as env:
        yield env


def day(value: str) -> date:
    return date.fromisoformat(value)
