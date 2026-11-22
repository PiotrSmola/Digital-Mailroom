"""Shutdown handling, SQL parameter hiding and the Host header allow list."""

import asyncio
import json
import time
import traceback

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from digital_mailroom.api import app as app_module
from digital_mailroom.api.app import SHUTDOWN_TIMEOUT_SECONDS, create_app
from digital_mailroom.config import Settings
from digital_mailroom.db.models import Department, User, UserRole
from digital_mailroom.db.session import create_engine
from digital_mailroom.messaging.connection import BrokerConnection

# ------------------------------------------------------------------------------- shutdown


class DisposeSpy:
    def __init__(self) -> None:
        self.calls = 0


@pytest.fixture
def dispose_spy(monkeypatch: pytest.MonkeyPatch) -> DisposeSpy:
    spy = DisposeSpy()
    original = AsyncEngine.dispose

    async def dispose(self: AsyncEngine, close: bool = True) -> None:
        spy.calls += 1
        await original(self, close)

    monkeypatch.setattr(AsyncEngine, "dispose", dispose)
    return spy


def test_the_shutdown_timeout_is_five_seconds() -> None:
    assert SHUTDOWN_TIMEOUT_SECONDS == 5.0


async def test_a_hanging_broker_close_is_cut_off_and_the_engine_is_still_disposed(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    dispose_spy: DisposeSpy,
    capsys: pytest.CaptureFixture[str],
) -> None:
    original_close = BrokerConnection.close

    async def hanging_close(self: BrokerConnection) -> None:
        await asyncio.sleep(3600)

    monkeypatch.setattr(BrokerConnection, "close", hanging_close)
    monkeypatch.setattr(app_module, "SHUTDOWN_TIMEOUT_SECONDS", 0.3)
    app: FastAPI = create_app(settings.model_copy(update={"log_level": "INFO"}))
    broker: BrokerConnection
    async with app.router.lifespan_context(app):
        broker = app.state.broker
        assert await broker.wait_connected(wait_seconds=10)
        started = time.monotonic()

    try:
        assert time.monotonic() - started < 2
        assert dispose_spy.calls == 1
        events = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]
        failed = [event for event in events if event.get("event") == "broker_close_failed"]
        assert len(failed) == 1
        assert "TimeoutError" in failed[0]["error"]
        assert any(event.get("event") == "api_stopped" for event in events)
    finally:
        monkeypatch.setattr(BrokerConnection, "close", original_close)
        await broker.close()  # the hung close left the real connection open


async def test_a_failing_broker_close_does_not_propagate_and_the_engine_is_disposed(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    dispose_spy: DisposeSpy,
    capsys: pytest.CaptureFixture[str],
) -> None:
    original_close = BrokerConnection.close

    async def failing_close(self: BrokerConnection) -> None:
        raise RuntimeError("broker exploded")

    monkeypatch.setattr(BrokerConnection, "close", failing_close)
    app: FastAPI = create_app(settings)
    broker: BrokerConnection
    async with app.router.lifespan_context(app):  # must exit without raising
        broker = app.state.broker

    try:
        assert dispose_spy.calls == 1
        events = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]
        failed = [event for event in events if event.get("event") == "broker_close_failed"]
        assert len(failed) == 1
        assert "broker exploded" in failed[0]["error"]
    finally:
        monkeypatch.setattr(BrokerConnection, "close", original_close)
        await broker.close()


async def test_a_normal_shutdown_closes_both_without_a_warning(
    settings: Settings, dispose_spy: DisposeSpy, capsys: pytest.CaptureFixture[str]
) -> None:
    app: FastAPI = create_app(settings)
    async with app.router.lifespan_context(app):
        broker: BrokerConnection = app.state.broker
        assert await broker.wait_connected(wait_seconds=10)

    assert dispose_spy.calls == 1
    assert broker.connection is None
    assert "broker_close_failed" not in capsys.readouterr().out


# ------------------------------------------------------------------------ hide_parameters


async def _duplicate_user_error(session: AsyncSession, email: str) -> str:
    """Insert the same email twice; return everything the IntegrityError would log."""
    for _ in range(2):
        session.add(
            User(
                email=email,
                password_hash="argon2-hash-that-must-not-leak",  # noqa: S106
                role=UserRole.REVIEWER,
                department=Department.ACCOUNTING,
                display_name="Distinctive Display Name",
            )
        )
        try:
            await session.flush()
        except IntegrityError as exc:
            return "\n".join([str(exc), repr(exc), *traceback.format_exception(exc)])
    pytest.fail("the second insert should have violated the unique email constraint")


async def test_an_integrity_error_does_not_contain_bound_parameters(
    db_session: AsyncSession,
) -> None:
    rendered = await _duplicate_user_error(db_session, "duplicate.person@wektra.example")

    assert "uq_users_email" in rendered
    assert "SQL parameters hidden" in rendered
    assert "argon2-hash-that-must-not-leak" not in rendered
    assert "Distinctive Display Name" not in rendered
    assert "[parameters:" not in rendered
    assert "INSERT INTO users" in rendered  # the statement itself is still reported


@pytest.mark.xfail(
    strict=True,
    reason=(
        "BUG: hide_parameters only hides SQLAlchemy's parameter list; PostgreSQL's own "
        "DETAIL ('Key (email)=(...) already exists') still puts the unique value in the "
        "exception text (db/session.py:24)"
    ),
)
async def test_an_integrity_error_does_not_contain_the_unique_key_value(
    db_session: AsyncSession,
) -> None:
    rendered = await _duplicate_user_error(db_session, "duplicate.person@wektra.example")

    assert "duplicate.person@wektra.example" not in rendered


def test_the_engine_is_created_with_hide_parameters(settings: Settings) -> None:
    engine = create_engine(settings)

    assert engine.sync_engine.hide_parameters is True


async def test_without_hide_parameters_the_value_would_leak(
    migrated_database: Settings,
) -> None:
    """Control: proves the test above can tell the difference."""
    engine = create_async_engine(migrated_database.database_url, hide_parameters=False)
    try:
        async with AsyncSession(engine) as session:
            for _ in range(2):
                session.add(
                    User(
                        email="control@wektra.example",
                        password_hash="leaky-hash",  # noqa: S106
                        role=UserRole.REVIEWER,
                        department=Department.ACCOUNTING,
                        display_name="Control",
                    )
                )
                try:
                    await session.flush()
                except IntegrityError as exc:
                    assert "leaky-hash" in str(exc)
                    return
    finally:
        await engine.dispose()
    pytest.fail("expected an IntegrityError")


# ------------------------------------------------------------------------------ Host header


def _app(settings: Settings, hosts: list[str] | None = None) -> FastAPI:
    update = {"allowed_hosts": hosts or ["127.0.0.1", "localhost", "api", "web"]}
    return create_app(settings.model_copy(update=update))


async def _get(app: FastAPI, path: str, host: str, **headers: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://placeholder") as http:
        return await http.get(path, headers={"host": host, **headers}, follow_redirects=False)


@pytest.mark.parametrize("path", ["/openapi.json", "/health", "/docs/", "/api/nothing"])
async def test_a_foreign_host_gets_400_on_every_path(settings: Settings, path: str) -> None:
    response = await _get(_app(settings), path, "evil.example")

    assert response.status_code == 400
    assert "location" not in response.headers


@pytest.mark.parametrize(
    "host",
    ["localhost.evil.example", "evil.example:8080", "localhost@evil.example", "127.0.0.2", ""],
)
async def test_lookalike_and_empty_hosts_are_rejected(settings: Settings, host: str) -> None:
    response = await _get(_app(settings), "/openapi.json", host)

    assert response.status_code == 400


@pytest.mark.parametrize(
    "host", ["127.0.0.1", "127.0.0.1:8080", "localhost", "localhost:8080", "api", "api:8000", "web"]
)
async def test_known_hosts_are_accepted_with_or_without_a_port(
    settings: Settings, host: str
) -> None:
    response = await _get(_app(settings), "/openapi.json", host)

    assert response.status_code == 200


async def test_testserver_is_only_accepted_when_configured(settings: Settings) -> None:
    assert (await _get(_app(settings), "/openapi.json", "testserver")).status_code == 400
    configured = _app(settings, ["testserver"])
    assert (await _get(configured, "/openapi.json", "testserver")).status_code == 200


async def test_the_docs_redirect_never_reflects_the_host_or_forwarded_host(
    settings: Settings,
) -> None:
    app = _app(settings)

    good = await _get(app, "/docs/", "localhost:8080", **{"x-forwarded-host": "evil.example"})
    assert good.status_code in {301, 302, 307, 308}
    assert "evil.example" not in good.headers["location"]
    assert good.headers["location"].startswith("http://localhost:8080/docs")

    bad = await _get(app, "/docs/", "evil.example")
    assert bad.status_code == 400
    assert "evil.example" not in bad.headers.get("location", "")
