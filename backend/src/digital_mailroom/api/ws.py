"""WebSocket `/ws`: live document events for the panel (`docs/api/events.md`, contract v1).

    browser --/ws--> nginx --> API instance --+-- EventHub: one exclusive, auto-delete queue
                                              |   bound to `events` with `document.#`
                                              +-- one LiveConnection per socket

**Handshake.** The `Origin` header is checked before accepting (missing or foreign: the
handshake is refused, uvicorn answers HTTP 403). Then the `dm_session` cookie: a bad or
expired token or a deleted user gets the socket accepted and closed at once with 4401.
A connection is only served once this instance is subscribed to the event stream (the
hub waits briefly for it after a start or a broker outage; otherwise 1013), and its first
message is `hello`: from then on no event is missed, so the panel refetches after it.

**Fan-out.** The hub parses every `DocumentEvent` once and offers it to each connection's
bounded queue without waiting; a connection's single writer task turns it into the
user's message (`project_event`), using `api/scope.py`'s `can_see_values` on the
department after the change and, for `document.removed`, on `previous_department`.

**User re-check.** Before delivering events (once per batch taken from the queue, and
only when the batch holds something this user would get) and on every ping tick, the
user is re-loaded by primary key: deleted -> 4401; role or department changed -> 1000
`user_changed`, and the event that triggered the check is not delivered. The token's
expiry closes the socket with 4401 when it comes.

**Broker outages.** aio-pika's robust channel re-declares the queue (same name), its
binding and the consumer after a reconnect; events published meanwhile were lost with the
old exclusive queue, so the hub sends `hello` again on every connection once the
subscription is restored, and the panel refetches everything.

**Slow clients.** Nothing is buffered without bound: a connection whose queue is full,
or whose socket does not take a message within `send_timeout_seconds`, is closed with
1013 (the panel reconnects with backoff and its next `hello` refetches everything), so
one stuck browser never holds up the others or grows the process's memory.

**Heartbeat.** `ping` every `heartbeat_seconds` (25); 4408 when the client has sent
nothing for `client_silence_seconds` (60). Any client frame other than `{"type": "pong"}`
(not JSON, an unknown type, binary, over 4 KiB) closes with 4400.

**Shutdown.** The router's lifespan starts the hub after the application's own startup
(so the broker connection exists) and stops it first on shutdown: open sockets are
closed with 1001, the consumer channel is closed (the exclusive queue is deleted) and no
task is left behind. Under uvicorn the server itself closes open sockets before the
lifespan shutdown runs, with 1012 (service restart); the panel reconnects on either.
"""

import asyncio
import contextlib
import dataclasses
import enum
import json
import socket
import time
import uuid
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from typing import Any, Final

import aio_pika
import pydantic
from aio_pika.abc import AbstractIncomingMessage, AbstractRobustChannel
from fastapi import APIRouter, FastAPI, WebSocket
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.websockets import WebSocketDisconnect, WebSocketState

from digital_mailroom.api.auth import AUTH_COOKIE_NAME, CurrentUser, decode_token, load_user
from digital_mailroom.api.origin import origin_allowed
from digital_mailroom.api.scope import can_see_values
from digital_mailroom.config import Settings
from digital_mailroom.db.session import create_session_factory
from digital_mailroom.log import get_logger
from digital_mailroom.messaging.connection import CHANNEL_CLOSE_TIMEOUT_SECONDS, BrokerConnection
from digital_mailroom.messaging.messages import (
    DocumentEvent,
    DocumentEventType,
    parse_document_event,
)
from digital_mailroom.messaging.topology import EVENTS_EXCHANGE

logger = get_logger(__name__)

WS_PATH: Final = "/ws"
PROTOCOL_VERSION: Final = 1
# The binding of each instance's queue: every document event.
EVENTS_BINDING_KEY: Final = "document.#"
REMOVED_TYPE: Final = "document.removed"
# Longest Origin header value put into a log line.
MAX_LOGGED_ORIGIN: Final = 200


class CloseCode(enum.IntEnum):
    """WebSocket close codes of the contract (`events.md`, "Close codes")."""

    NORMAL = 1000  # from the server only with reason `user_changed`
    GOING_AWAY = 1001  # server shutting down
    INTERNAL_ERROR = 1011
    TRY_AGAIN_LATER = 1013  # not subscribed to events (broker down), or a too slow client
    INVALID_MESSAGE = 4400
    NOT_AUTHENTICATED = 4401
    HEARTBEAT_TIMEOUT = 4408


# Close reasons: error codes of the contract (`ErrorCode`), plus `user_changed`.
REASON_NOT_AUTHENTICATED: Final = "not_authenticated"
REASON_INVALID_REQUEST: Final = "invalid_request"
REASON_INTERNAL_ERROR: Final = "internal_error"
REASON_USER_CHANGED: Final = "user_changed"


@dataclasses.dataclass(frozen=True, slots=True)
class WsOptions:
    """Timings and limits of `/ws`. The defaults are the contract's; tests shorten them.

    Set `app.state.ws_options` before the application starts to override them.
    """

    heartbeat_seconds: int = 25
    client_silence_seconds: float = 60.0
    # How long a new connection waits for the event subscription (start-up, an outage).
    subscribe_wait_seconds: float = 3.0
    # Longest time one message may take to be handed to the socket (a slow client).
    send_timeout_seconds: float = 10.0
    # Messages waiting for one connection before it counts as too slow.
    queue_size: int = 256
    # Most queued messages delivered after one user re-check.
    batch_size: int = 64
    max_client_frame_bytes: int = 4096
    # Bounds on closing a socket and on the user re-check query.
    close_timeout_seconds: float = 5.0
    user_check_timeout_seconds: float = 5.0
    # How long shutdown waits for open connections to finish closing.
    shutdown_timeout_seconds: float = 5.0


@dataclasses.dataclass(frozen=True, slots=True)
class Close:
    code: int
    reason: str = ""


# ------------------------------------------------------------------ server messages


def _timestamp(at: datetime) -> str:
    """RFC 3339, UTC, milliseconds, `Z` (as everywhere in the contract)."""
    return at.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def hello_message(heartbeat_seconds: int, at: datetime) -> dict[str, Any]:
    return {
        "type": "hello",
        "protocol": PROTOCOL_VERSION,
        "heartbeatSeconds": heartbeat_seconds,
        "at": _timestamp(at),
    }


def ping_message(at: datetime) -> dict[str, Any]:
    return {"type": "ping", "at": _timestamp(at)}


def project_event(event: DocumentEvent, user: CurrentUser) -> dict[str, Any] | None:
    """The message `user` gets for `event`, or None when it is none of their business.

    The user sees the document after the change: the event itself (camelCase, internal
    fields dropped). They could only see it before (a `status_changed` that moved it out
    of their department, or took one of their own uploads into a department): a
    `document.removed`. Otherwise nothing. An event without `version` or
    `assignment_version` (an outbox row written before the field existed) is never
    forwarded: the contract requires both.
    """
    if event.version is None or event.assignment_version is None:
        return None
    document_id = str(event.document_id)
    at = _timestamp(event.at)
    if can_see_values(event.department, event.uploaded_by, user):
        return {
            "type": event.type.value,
            "id": document_id,
            "status": event.status.value,
            "department": event.department.value if event.department is not None else None,
            "at": at,
            "version": event.version,
            "assignmentVersion": event.assignment_version,
        }
    if event.type is DocumentEventType.STATUS_CHANGED and can_see_values(
        event.previous_department, event.uploaded_by, user
    ):
        return {
            "type": REMOVED_TYPE,
            "id": document_id,
            "at": at,
            "version": event.version,
            "assignmentVersion": event.assignment_version,
        }
    return None


def _encode(message: Mapping[str, Any]) -> str:
    return json.dumps(message, ensure_ascii=False, separators=(",", ":"))


def _valid_client_message(text: str, max_bytes: int) -> bool:
    if len(text) > max_bytes or len(text.encode()) > max_bytes:
        return False
    try:
        message = json.loads(text)
    except ValueError:
        return False
    return isinstance(message, dict) and message == {"type": "pong"}


# ------------------------------------------------------------------------ connection


class _Hello:
    """Queue item: send `hello` (on connect, and after the subscription was restored)."""


class _Ping:
    """Queue item: send `ping`."""


_HELLO: Final = _Hello()
_PING: Final = _Ping()
_Item = _Hello | _Ping | DocumentEvent


def _user_changed(before: CurrentUser, after: CurrentUser) -> bool:
    return before.role != after.role or before.department != after.department


class LiveConnection:
    """One accepted socket of one signed-in user; see the module documentation."""

    def __init__(
        self,
        websocket: WebSocket,
        user: CurrentUser,
        expires_at: datetime,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        options: WsOptions,
    ) -> None:
        self._websocket = websocket
        self.user = user
        self._expires_at = expires_at
        self._session_factory = session_factory
        self._options = options
        self._queue: asyncio.Queue[_Item] = asyncio.Queue(maxsize=options.queue_size)
        self._overflow = asyncio.Event()
        self._last_received = time.monotonic()
        self.close_sent: Close | None = None

    # Called by the hub, never blocks.
    def offer(self, item: _Item) -> None:
        if self._overflow.is_set():
            return
        try:
            self._queue.put_nowait(item)
        except asyncio.QueueFull:
            self._overflow.set()

    async def serve(self, stopping: asyncio.Event) -> Close | None:
        """Run until the client leaves or the server closes; return the close sent."""
        tasks: set[asyncio.Task[Close | None]] = {
            asyncio.create_task(self._receive(), name="ws-receive"),
            asyncio.create_task(self._send_loop(), name="ws-send"),
            asyncio.create_task(self._tick(), name="ws-tick"),
            asyncio.create_task(self._wait_overflow(), name="ws-overflow"),
            asyncio.create_task(self._wait_stopping(stopping), name="ws-stopping"),
        }
        close: Close | None = None
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            close = self._outcome(done)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if close is not None:
            await self._close(close)
        return close

    def _outcome(self, done: set[asyncio.Task[Close | None]]) -> Close | None:
        # Several tasks can finish in the same loop iteration: an error wins over a
        # disconnect, the most specific close over the generic ones.
        closes: list[Close] = []
        disconnected = False
        for task in done:
            exc = task.exception()
            if exc is not None:
                if isinstance(exc, WebSocketDisconnect | OSError):
                    disconnected = True
                    continue
                logger.error("ws_connection_failed", user_id=str(self.user.id), exc_info=exc)
                closes.append(Close(CloseCode.INTERNAL_ERROR, REASON_INTERNAL_ERROR))
                continue
            result = task.result()
            if result is None:
                disconnected = True
            else:
                closes.append(result)
        if disconnected:
            return None
        return closes[0] if closes else None

    async def _close(self, close: Close) -> None:
        websocket = self._websocket
        if (
            websocket.client_state is not WebSocketState.CONNECTED
            or websocket.application_state is not WebSocketState.CONNECTED
        ):
            return
        self.close_sent = close
        # Bounded: a client that stopped reading may never take the close frame either.
        with contextlib.suppress(Exception):
            await asyncio.wait_for(
                websocket.close(close.code, close.reason or None),
                timeout=self._options.close_timeout_seconds,
            )

    # --------------------------------------------------------------- client frames

    async def _receive(self) -> Close | None:
        max_bytes = self._options.max_client_frame_bytes
        while True:
            message = await self._websocket.receive()
            if message["type"] == "websocket.disconnect":
                return None
            self._last_received = time.monotonic()
            text = message.get("text")
            if not isinstance(text, str) or not _valid_client_message(text, max_bytes):
                return Close(CloseCode.INVALID_MESSAGE, REASON_INVALID_REQUEST)

    # -------------------------------------------------------------- server frames

    async def _send_loop(self) -> Close | None:
        while True:
            batch = [await self._queue.get()]
            while len(batch) < self._options.batch_size and not self._queue.empty():
                batch.append(self._queue.get_nowait())
            # The user is re-checked only when the batch holds something they would get
            # (pings are re-checked by the ticker); an event that reaches nobody needs
            # no query, and a changed user is still noticed within one heartbeat.
            outgoing = [self._render(item) for item in batch]
            if any(
                message is not None and isinstance(item, DocumentEvent)
                for item, message in zip(batch, outgoing, strict=True)
            ):
                close = await self._recheck_user()
                if close is not None:
                    return close  # nothing of this batch goes out on the old connection
            for message in outgoing:
                if message is None:
                    continue
                try:
                    async with asyncio.timeout(self._options.send_timeout_seconds):
                        await self._websocket.send_text(_encode(message))
                except TimeoutError:
                    logger.warning("ws_client_too_slow", user_id=str(self.user.id))
                    return Close(CloseCode.TRY_AGAIN_LATER)

    def _render(self, item: _Item) -> dict[str, Any] | None:
        now = datetime.now(UTC)
        if isinstance(item, _Hello):
            return hello_message(self._options.heartbeat_seconds, now)
        if isinstance(item, _Ping):
            return ping_message(now)
        return project_event(item, self.user)

    async def _wait_overflow(self) -> Close | None:
        await self._overflow.wait()
        logger.warning("ws_client_too_slow", user_id=str(self.user.id), queued=self._queue.qsize())
        return Close(CloseCode.TRY_AGAIN_LATER)

    @staticmethod
    async def _wait_stopping(stopping: asyncio.Event) -> Close | None:
        await stopping.wait()
        return Close(CloseCode.GOING_AWAY)

    # ------------------------------------------------------------ timers, user

    async def _tick(self) -> Close | None:
        options = self._options
        start = time.monotonic()
        expires = start + (self._expires_at - datetime.now(UTC)).total_seconds()
        next_ping = start + options.heartbeat_seconds
        while True:
            now = time.monotonic()
            silent_until = self._last_received + options.client_silence_seconds
            await asyncio.sleep(max(0.0, min(next_ping, silent_until, expires) - now))
            now = time.monotonic()
            if now >= expires:
                return Close(CloseCode.NOT_AUTHENTICATED, REASON_NOT_AUTHENTICATED)
            if now >= self._last_received + options.client_silence_seconds:
                return Close(CloseCode.HEARTBEAT_TIMEOUT)
            if now >= next_ping:
                close = await self._recheck_user()
                if close is not None:
                    return close
                self.offer(_PING)
                next_ping = now + options.heartbeat_seconds

    async def _recheck_user(self) -> Close | None:
        try:
            async with (
                asyncio.timeout(self._options.user_check_timeout_seconds),
                self._session_factory() as session,
            ):
                fresh = await load_user(session, self.user.id)
        except Exception as exc:
            logger.error("ws_user_check_failed", user_id=str(self.user.id), error=repr(exc))
            return Close(CloseCode.INTERNAL_ERROR, REASON_INTERNAL_ERROR)
        if fresh is None:
            return Close(CloseCode.NOT_AUTHENTICATED, REASON_NOT_AUTHENTICATED)
        if _user_changed(self.user, fresh):
            return Close(CloseCode.NORMAL, REASON_USER_CHANGED)
        return None


# ------------------------------------------------------------------------------- hub


def _queue_name() -> str:
    """This instance's queue: readable in the management UI, unique per process start."""
    host = "".join(c if c.isalnum() or c in "-_" else "-" for c in socket.gethostname())
    return f"q.ws.{host[:40]}.{uuid.uuid4().hex[:12]}"


class EventHub:
    """This instance's subscription to `events` and the set of open connections."""

    def __init__(self, broker: BrokerConnection, options: WsOptions) -> None:
        self._broker = broker
        self.options = options
        self.queue_name = _queue_name()
        self._connections: set[LiveConnection] = set()
        self._idle = asyncio.Event()
        self._idle.set()
        self._subscribed = asyncio.Event()
        self.stopping = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._channel: AbstractRobustChannel | None = None
        self.events_received = 0

    @property
    def subscribed(self) -> bool:
        return self._subscribed.is_set()

    @property
    def connection_count(self) -> int:
        return len(self._connections)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._subscribe(), name="ws-events-subscribe")

    async def _subscribe(self) -> None:
        async def setup(connection: aio_pika.RobustConnection) -> AbstractRobustChannel:
            channel: AbstractRobustChannel = await connection.channel()
            # Registered before consuming, so a link lost right after the setup is seen.
            channel.close_callbacks.add(self._on_link_lost)
            channel.reopen_callbacks.add(self._on_channel_restored)
            exchange = await channel.declare_exchange(
                EVENTS_EXCHANGE, aio_pika.ExchangeType.TOPIC, durable=True
            )
            # Exclusive and auto-delete: the queue lives as long as this instance's
            # connection; aio-pika re-declares it under the same name after a reconnect.
            queue = await channel.declare_queue(self.queue_name, exclusive=True, auto_delete=True)
            await queue.bind(exchange, routing_key=EVENTS_BINDING_KEY)
            # no_ack: the events are hints (the panel refetches), and a lost link loses
            # the queue anyway; the fan-out below never blocks.
            await queue.consume(self._on_message, no_ack=True)
            return channel

        try:
            self._channel = await self._broker.run_setup(setup)
        except RuntimeError:  # the broker connection was closed (shutdown) first
            return
        connection = self._broker.connection
        if connection is not None:
            connection.close_callbacks.add(self._on_link_lost)
        self._subscribed.set()
        logger.info("ws_events_subscribed", queue=self.queue_name)

    def _on_link_lost(self, *_: Any) -> None:
        if self._subscribed.is_set():
            self._subscribed.clear()
            if not self.stopping.is_set():
                logger.warning("ws_events_unsubscribed", connections=len(self._connections))

    def _on_channel_restored(self, *_: Any) -> None:
        # The queue, its binding and the consumer are back. Whatever was published while
        # they were gone was not delivered: every panel refetches after this hello.
        self._subscribed.set()
        logger.info("ws_events_resubscribed", connections=len(self._connections))
        for connection in tuple(self._connections):
            connection.offer(_HELLO)

    async def _on_message(self, message: AbstractIncomingMessage) -> None:
        try:
            event = parse_document_event(message.body)
        except pydantic.ValidationError:
            logger.warning("ws_event_invalid", message_id=message.message_id)
            return
        if event.version is None or event.assignment_version is None:
            logger.warning(
                "ws_event_without_version",
                document_id=str(event.document_id),
                message_id=message.message_id,
            )
            return
        self.dispatch(event)

    def dispatch(self, event: DocumentEvent) -> None:
        """Offer `event` to every open connection (never waits; see "Slow clients")."""
        self.events_received += 1
        for connection in tuple(self._connections):
            connection.offer(event)

    async def wait_subscribed(self, within: float) -> bool:
        if self._subscribed.is_set():
            return True
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._subscribed.wait(), timeout=within)
        return self._subscribed.is_set()

    async def serve(self, connection: LiveConnection) -> Close | None:
        """Register `connection`, greet it and serve it until it ends."""
        self._connections.add(connection)
        self._idle.clear()
        try:
            # Registered first, then greeted: every event from here on reaches it.
            connection.offer(_HELLO)
            return await connection.serve(self.stopping)
        finally:
            self._connections.discard(connection)
            if not self._connections:
                self._idle.set()

    async def stop(self) -> None:
        """Close every socket with 1001, stop consuming, leave no task behind."""
        self.stopping.set()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._idle.wait(), timeout=self.options.shutdown_timeout_seconds)
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._subscribed.clear()
        channel, self._channel = self._channel, None
        if channel is not None:
            # Closing the channel cancels the consumer, so the auto-delete queue goes.
            with contextlib.suppress(Exception):
                await asyncio.wait_for(channel.close(), timeout=CHANNEL_CLOSE_TIMEOUT_SECONDS)
        connection = self._broker.connection
        if connection is not None:
            connection.close_callbacks.discard(self._on_link_lost)


# ------------------------------------------------------------------------ endpoint


def _session_factory(app: FastAPI) -> async_sessionmaker[AsyncSession]:
    factory: async_sessionmaker[AsyncSession] | None = getattr(app.state, "session_factory", None)
    if factory is None:
        factory = create_session_factory(app.state.engine)
        app.state.session_factory = factory
    return factory


async def _authenticate(
    websocket: WebSocket, settings: Settings, factory: async_sessionmaker[AsyncSession]
) -> tuple[CurrentUser, datetime] | None:
    token = websocket.cookies.get(AUTH_COOKIE_NAME)
    if not token:
        return None
    claims = decode_token(token, settings)
    if claims is None:
        return None
    async with factory() as session:
        user = await load_user(session, claims.user_id)
    return (user, claims.expires_at) if user is not None else None


@contextlib.asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    options: WsOptions = getattr(app.state, "ws_options", None) or WsOptions()
    hub = EventHub(app.state.broker, options)
    app.state.event_hub = hub
    hub.start()
    try:
        yield
    finally:
        await hub.stop()


router = APIRouter(lifespan=_lifespan)


@router.websocket(WS_PATH)
async def live_events(websocket: WebSocket) -> None:
    """Live document events (`docs/api/events.md`)."""
    app: FastAPI = websocket.app
    settings: Settings = app.state.settings
    hub: EventHub = app.state.event_hub
    origin = websocket.headers.get("origin")
    if not origin_allowed(origin, settings):
        logger.info("ws_origin_refused", origin=origin[:MAX_LOGGED_ORIGIN] if origin else None)
        await websocket.close()  # before accept: uvicorn answers the handshake with 403
        return

    factory = _session_factory(app)
    try:
        authenticated = await _authenticate(websocket, settings, factory)
    except Exception as exc:
        logger.error("ws_authentication_failed", error=repr(exc))
        await websocket.accept()
        await websocket.close(CloseCode.INTERNAL_ERROR, REASON_INTERNAL_ERROR)
        return
    await websocket.accept()
    if authenticated is None:
        await websocket.close(CloseCode.NOT_AUTHENTICATED, REASON_NOT_AUTHENTICATED)
        return
    if hub.stopping.is_set():
        await websocket.close(CloseCode.GOING_AWAY)
        return
    if not await hub.wait_subscribed(hub.options.subscribe_wait_seconds):
        logger.warning("ws_refused_not_subscribed")
        await websocket.close(CloseCode.TRY_AGAIN_LATER)
        return

    user, expires_at = authenticated
    connection = LiveConnection(
        websocket, user, expires_at, session_factory=factory, options=hub.options
    )
    logger.info("ws_connected", user_id=str(user.id), connections=hub.connection_count + 1)
    close = await hub.serve(connection)
    logger.info(
        "ws_disconnected",
        user_id=str(user.id),
        code=close.code if close is not None else None,
        reason=close.reason if close is not None and close.reason else None,
    )
