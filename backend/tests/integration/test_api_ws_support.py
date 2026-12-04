"""Helpers for the `/ws` tests (no tests here): live API servers, users, clients, events.

The WebSocket needs a real server (an HTTP upgrade, close codes on the wire, an Origin
refused before the handshake), so each test runs the application under uvicorn in this
event loop on a free port, against the real PostgreSQL and RabbitMQ of
compose.test.yaml, and talks to it with the `websockets` client.
"""

import asyncio
import contextlib
import json
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal, cast

import aio_pika
import uvicorn
from aio_pika.abc import AbstractConnection, AbstractExchange
from aiormq.exceptions import ChannelLockedResource, ChannelNotFoundEntity
from fastapi import FastAPI
from sqlalchemy import delete, update
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed
from websockets.typing import Origin

from digital_mailroom.api.app import create_app
from digital_mailroom.api.auth import AUTH_COOKIE_NAME, TOKEN_LIFETIME, hash_password, issue_token
from digital_mailroom.api.ws import EventHub, WsOptions
from digital_mailroom.config import Settings
from digital_mailroom.db.models import Department, User, UserRole
from digital_mailroom.db.session import create_engine, create_session_factory
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.messaging.events import document_created, status_changed
from digital_mailroom.messaging.messages import DocumentEvent
from digital_mailroom.messaging.topology import EVENTS_EXCHANGE

ALLOWED_ORIGIN: Final = "http://localhost:8080"
FOREIGN_ORIGIN: Final = "http://evil.example"
# A password hash computed once (argon2 is slow on purpose).
_PASSWORD_HASH: Final = hash_password("ws-test-password")


async def wait_for(predicate: Callable[[], bool], limit_seconds: float) -> bool:
    deadline = time.monotonic() + limit_seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return predicate()


# ---------------------------------------------------------------------------- server


@dataclass
class LiveServer:
    app: FastAPI
    server: uvicorn.Server
    task: "asyncio.Task[None]"
    port: int

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/ws"

    @property
    def hub(self) -> EventHub:
        hub: EventHub = self.app.state.event_hub
        return hub

    async def stop(self) -> None:
        self.server.should_exit = True
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(self.task, timeout=20)


async def start_server(
    app: FastAPI, *, lifespan: Literal["on", "off"] = "on", wait_subscribed: bool = True
) -> LiveServer:
    config = uvicorn.Config(
        app, host="127.0.0.1", port=0, lifespan=lifespan, log_config=None, access_log=False
    )
    server = uvicorn.Server(config)
    # The test process keeps its own signal handling.
    server.capture_signals = contextlib.nullcontext  # type: ignore[method-assign,assignment]
    task = asyncio.create_task(server.serve(), name="uvicorn-test-server")
    assert await wait_for(lambda: server.started or task.done(), 20), "uvicorn did not start"
    assert not task.done(), "uvicorn failed to start"
    port = int(server.servers[0].sockets[0].getsockname()[1])
    live = LiveServer(app=app, server=server, task=task, port=port)
    if wait_subscribed:
        assert await wait_for(lambda: live.hub.subscribed, 20), "the hub did not subscribe"
    return live


def build_app(settings: Settings, options: WsOptions | None = None) -> FastAPI:
    app = create_app(settings)
    if options is not None:
        app.state.ws_options = options
    return app


@contextlib.asynccontextmanager
async def running_server(
    settings: Settings, options: WsOptions | None = None, *, wait_subscribed: bool = True
) -> AsyncIterator[LiveServer]:
    live = await start_server(build_app(settings, options), wait_subscribed=wait_subscribed)
    try:
        yield live
    finally:
        await live.stop()


# ----------------------------------------------------------------------------- users


@dataclass(frozen=True)
class WsUser:
    id: uuid.UUID
    role: UserRole
    department: Department | None


class Users:
    """Create, change and delete users of the scratch database; issue their tokens."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._engine = create_engine(settings)
        self._factory = create_session_factory(self._engine)

    async def close(self) -> None:
        await self._engine.dispose()

    async def create(self, role: UserRole, department: Department | None = None) -> WsUser:
        user_id = uuid.uuid4()
        async with self._factory() as session, session.begin():
            session.add(
                User(
                    id=user_id,
                    email=f"{user_id.hex[:10]}@ws.test",
                    password_hash=_PASSWORD_HASH,
                    role=role,
                    department=department,
                    display_name=f"WS {role.value}",
                )
            )
        return WsUser(id=user_id, role=role, department=department)

    async def admin(self) -> WsUser:
        return await self.create(UserRole.ADMIN)

    async def reviewer(self, department: Department) -> WsUser:
        return await self.create(UserRole.REVIEWER, department)

    async def update(self, user: WsUser, **values: Any) -> None:
        async with self._factory() as session, session.begin():
            await session.execute(update(User).where(User.id == user.id).values(**values))

    async def delete(self, user: WsUser) -> None:
        async with self._factory() as session, session.begin():
            await session.execute(delete(User).where(User.id == user.id))

    def token(self, user: WsUser | uuid.UUID, *, now: datetime | None = None) -> str:
        user_id = user.id if isinstance(user, WsUser) else user
        return issue_token(user_id, self.settings, now=now)

    def token_expiring_in(self, user: WsUser, seconds: float) -> str:
        return self.token(user, now=datetime.now(UTC) - TOKEN_LIFETIME + timedelta(seconds=seconds))


# ---------------------------------------------------------------------------- client


def cookie(token: str) -> dict[str, str]:
    return {"Cookie": f"{AUTH_COOKIE_NAME}={token}"}


@contextlib.asynccontextmanager
async def ws_client(
    url: str,
    *,
    token: str | None = None,
    origin: str | None = ALLOWED_ORIGIN,
    extra_headers: dict[str, str] | None = None,
    **kwargs: Any,
) -> AsyncIterator[ClientConnection]:
    headers = {**(cookie(token) if token is not None else {}), **(extra_headers or {})}
    async with connect(
        url,
        origin=cast(Origin, origin) if origin is not None else None,
        additional_headers=headers or None,
        open_timeout=10,
        close_timeout=2,
        ping_interval=None,
        **kwargs,
    ) as websocket:
        yield websocket


async def receive(websocket: ClientConnection, within: float = 5.0) -> dict[str, Any]:
    raw = await asyncio.wait_for(websocket.recv(), timeout=within)
    assert isinstance(raw, str), raw
    message: dict[str, Any] = json.loads(raw)
    return message


async def receive_hello(websocket: ClientConnection, within: float = 5.0) -> dict[str, Any]:
    message = await receive(websocket, within)
    assert message["type"] == "hello", message
    return message


async def receive_until(
    websocket: ClientConnection, predicate: Callable[[dict[str, Any]], bool], within: float = 5.0
) -> list[dict[str, Any]]:
    """Messages up to and including the first that matches (pings skipped)."""
    received: list[dict[str, Any]] = []
    deadline = time.monotonic() + within
    while True:
        message = await receive(websocket, max(0.01, deadline - time.monotonic()))
        if message["type"] == "ping":
            continue
        received.append(message)
        if predicate(message):
            return received


@dataclass(frozen=True)
class Closed:
    code: int | None
    reason: str
    messages: list[dict[str, Any]]


async def wait_closed(websocket: ClientConnection, within: float = 5.0) -> Closed:
    """Read until the server closes; return the close code, reason and what came first."""
    messages: list[dict[str, Any]] = []
    deadline = time.monotonic() + within
    try:
        while True:
            raw = await asyncio.wait_for(
                websocket.recv(), timeout=max(0.01, deadline - time.monotonic())
            )
            if isinstance(raw, str):
                messages.append(json.loads(raw))
    except ConnectionClosed as closed:
        frame = closed.rcvd
        return Closed(
            code=frame.code if frame is not None else None,
            reason=frame.reason if frame is not None else "",
            messages=messages,
        )


async def assert_open_quietly(websocket: ClientConnection, seconds: float) -> None:
    """Nothing but pings arrives for `seconds`, and the socket stays open."""
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0:
        try:
            raw = await asyncio.wait_for(websocket.recv(), timeout=left)
        except TimeoutError:
            break
        assert isinstance(raw, str)
        message = json.loads(raw)
        assert message["type"] == "ping", message


# ---------------------------------------------------------------------------- broker


class EventPublisher:
    """Publishes `DocumentEvent`s on `events` the way the outbox relay does."""

    def __init__(self, settings: Settings) -> None:
        self._url = settings.rabbitmq_url
        self._connection: AbstractConnection | None = None
        self._exchange: AbstractExchange | None = None

    async def __aenter__(self) -> "EventPublisher":
        self._connection = await aio_pika.connect(self._url)
        channel = await self._connection.channel(publisher_confirms=True)
        self._exchange = await channel.declare_exchange(
            EVENTS_EXCHANGE, aio_pika.ExchangeType.TOPIC, durable=True
        )
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._connection is not None:
            await self._connection.close()

    @property
    def connection(self) -> AbstractConnection:
        assert self._connection is not None
        return self._connection

    async def publish(self, event: DocumentEvent) -> None:
        assert self._exchange is not None
        await self._exchange.publish(
            aio_pika.Message(event.to_json_bytes(), content_type="application/json"),
            routing_key=event.routing_key,
        )

    async def publish_raw(self, body: bytes, routing_key: str) -> None:
        assert self._exchange is not None
        await self._exchange.publish(aio_pika.Message(body), routing_key=routing_key)

    async def queue_exists(self, name: str) -> bool:
        """Whether the queue exists; an API instance's exclusive queue counts too."""
        channel = await self.connection.channel()
        try:
            await channel.declare_queue(name, passive=True)
        except ChannelNotFoundEntity:
            return False
        except ChannelLockedResource:  # exclusive to another connection: it exists
            return True
        await channel.close()
        return True

    async def publish_many(self, events: list[DocumentEvent], chunk: int = 200) -> None:
        """Publish in order, waiting for the confirms of a chunk at a time (fast)."""
        assert self._exchange is not None
        exchange = self._exchange
        for start in range(0, len(events), chunk):
            confirms = [
                exchange.publish(
                    aio_pika.Message(event.to_json_bytes(), content_type="application/json"),
                    routing_key=event.routing_key,
                )
                for event in events[start : start + chunk]
            ]
            await asyncio.gather(*confirms)


def changed(
    *,
    department: Department | None,
    previous: Department | None,
    uploaded_by: uuid.UUID | None = None,
    status: DocumentStatus = DocumentStatus.CLASSIFIED,
    version: int = 3,
    document_id: uuid.UUID | None = None,
    assignment_version: int = 1,
) -> DocumentEvent:
    return status_changed(
        document_id or uuid.uuid4(),
        status=status,
        version=version,
        assignment_version=assignment_version,
        department=department,
        previous_department=previous,
        uploaded_by=uploaded_by,
    )


def created(uploaded_by: uuid.UUID | None, document_id: uuid.UUID | None = None) -> DocumentEvent:
    return document_created(document_id or uuid.uuid4(), version=1, uploaded_by=uploaded_by)


def expected_message(event: DocumentEvent, *, removed: bool = False) -> dict[str, Any]:
    """The panel message for `event`, written out independently of `project_event`."""
    at = event.at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + (
        f"{event.at.astimezone(UTC).microsecond // 1000:03d}Z"
    )
    if removed:
        return {
            "type": "document.removed",
            "id": str(event.document_id),
            "at": at,
            "version": event.version,
            "assignmentVersion": event.assignment_version,
        }
    return {
        "type": event.type.value,
        "id": str(event.document_id),
        "status": event.status.value,
        "department": event.department.value if event.department is not None else None,
        "at": at,
        "version": event.version,
        "assignmentVersion": event.assignment_version,
    }


def ws_task_names() -> set[str]:
    """Names of the live `/ws` tasks (hub subscription, per-connection tasks)."""
    return {
        task.get_name()
        for task in asyncio.all_tasks()
        if task.get_name().startswith(("ws-", "uvicorn-test-server"))
    }


class BrokerProxy:
    """TCP forwarder to the test broker; `stop()` severs every link like an outage.

    `start()` again listens on the same port, so a client configured with it reconnects.
    """

    def __init__(self, host: str, port: int) -> None:
        self._target = (host, port)
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        self.port = 0

    def via(self, settings: Settings) -> Settings:
        return settings.model_copy(
            update={"rabbitmq_host": "127.0.0.1", "rabbitmq_port": self.port}
        )

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
        for writer in list(self._writers):
            writer.close()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._writers.clear()
        if server is not None:
            await asyncio.wait_for(server.wait_closed(), timeout=5)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._tasks.add(task)
        try:
            upstream_reader, upstream_writer = await asyncio.open_connection(*self._target)
        except OSError:
            writer.close()
            self._tasks.discard(task)
            return
        self._writers.update({writer, upstream_writer})

        async def pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            try:
                while data := await src.read(65536):
                    dst.write(data)
                    await dst.drain()
            except OSError:
                pass
            finally:
                dst.close()

        try:
            await asyncio.gather(pipe(reader, upstream_writer), pipe(upstream_reader, writer))
        finally:
            self._tasks.discard(task)
