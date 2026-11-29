"""One long-lived, self-healing RabbitMQ connection per process.

The API opens it at startup and closes it at shutdown. Startup does not wait for the
broker: when RabbitMQ is not reachable yet, the connection keeps retrying in the
background and `/health` reports it as not ready. aio-pika's robust connection then
restores the link (and its channels and consumers) whenever it drops, retrying every
`reconnect_interval` seconds. Later stages reuse the same connection for publishing and
for consumers; see `BrokerConnection.ready()` and `BrokerConnection.run_setup()`.

A lost link is logged once (`broker_disconnected`) and its recovery once
(`broker_reconnected`); see digital_mailroom.log for how the client libraries'
per-attempt messages are kept from flooding the logs.
"""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any, Final

import aio_pika
from aio_pika.abc import AbstractRobustChannel
from aiormq.exceptions import ChannelInvalidStateError
from yarl import URL

from digital_mailroom.log import get_logger

logger = get_logger(__name__)

DEFAULT_RECONNECT_INTERVAL_SECONDS = 5.0
DEFAULT_CONNECT_TIMEOUT_SECONDS = 5.0
# AMQP heartbeat timeout in seconds, negotiated with the broker. aiormq treats the peer
# as dead after about three missed heartbeats, so a silent link (paused container,
# network partition) is noticed within roughly a minute instead of three with the 60 s
# default. RabbitMQ advises against values below 5 s (false positives on busy hosts).
# A refused or reset connection (e.g. `docker kill`) is noticed immediately anyway.
DEFAULT_HEARTBEAT_SECONDS = 15
# Longest error text put into a log line (a server close reason can be long).
MAX_REASON_LENGTH: Final = 200


# How long closing a channel left over from a failed setup attempt may take.
CHANNEL_CLOSE_TIMEOUT_SECONDS: Final = 2.0

# The channels opened by the `run_setup` attempt running in this context (task), if any.
_setup_channels: ContextVar[list[AbstractRobustChannel] | None] = ContextVar(
    "broker_setup_channels", default=None
)


class _TrackingRobustConnection(aio_pika.RobustConnection):
    """A robust connection that tells `run_setup` which channels a setup attempt opened."""

    def channel(
        self,
        channel_number: int | None = None,
        publisher_confirms: bool = True,
        on_return_raises: bool = False,
    ) -> AbstractRobustChannel:
        channel = super().channel(
            channel_number=channel_number,
            publisher_confirms=publisher_confirms,
            on_return_raises=on_return_raises,
        )
        opened = _setup_channels.get()
        if opened is not None:
            opened.append(channel)
        return channel


async def _close_channels(channels: list[AbstractRobustChannel]) -> None:
    """Close channels of a failed setup attempt, so aio-pika never restores them."""
    for channel in channels:
        # close() marks a robust channel as closed by us before it talks to the broker,
        # so it is not restored even when the link is down and the close itself fails.
        with contextlib.suppress(Exception):
            await asyncio.wait_for(channel.close(), timeout=CHANNEL_CLOSE_TIMEOUT_SECONDS)
    channels.clear()


def _reason(exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    if len(text) > MAX_REASON_LENGTH:
        return text[: MAX_REASON_LENGTH - 3] + "..."
    return text


def _is_link_error(exc: BaseException) -> bool:
    """Whether `exc` means "the link went away", not "the setup itself is wrong".

    ConnectionError covers aiormq's AMQPConnectionError and its subclasses (e.g. a
    connection closed under an open channel) as well as socket errors. A channel closed
    by the broker for a bad request (PRECONDITION_FAILED, NOT_FOUND) is not a link error.
    """
    if isinstance(exc, ConnectionError | ChannelInvalidStateError):
        return True
    # aio-pika's Connection.channel() on a connection that has no transport (yet).
    return type(exc) is RuntimeError and str(exc) == "Connection was not opened"


class BrokerConnection:
    def __init__(
        self,
        url: str,
        *,
        reconnect_interval: float = DEFAULT_RECONNECT_INTERVAL_SECONDS,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
        heartbeat: int = DEFAULT_HEARTBEAT_SECONDS,
    ) -> None:
        self._url = url
        self._reconnect_interval = reconnect_interval
        self._connect_timeout = connect_timeout
        self._heartbeat = heartbeat
        self._connection: aio_pika.RobustConnection | None = None
        self._connect_task: asyncio.Task[None] | None = None
        self._closing = False
        self._was_closed = False
        self._link_up = False
        # Whether the current connection has been up at least once (for ready()'s error).
        self._ever_up = False

    @property
    def connection(self) -> aio_pika.RobustConnection | None:
        """The underlying robust connection, once created (it may be reconnecting)."""
        return self._connection

    @property
    def is_connected(self) -> bool:
        connection = self._connection
        return connection is not None and not connection.is_closed and connection.connected.is_set()

    def start(self) -> None:
        """Begin connecting in the background. Returns immediately.

        Calling it again while running does nothing; after `close()` it starts afresh.
        """
        if self._connection is not None:
            return
        self._closing = False
        self._was_closed = False
        self._link_up = False
        self._ever_up = False
        # aiormq only reads the heartbeat from the URL query, not from keyword arguments.
        # fail_fast=False: keep retrying the first connect instead of raising, so the
        # process can start before the broker is up.
        connection = _TrackingRobustConnection(
            URL(self._url).update_query(heartbeat=self._heartbeat),
            reconnect_interval=self._reconnect_interval,
            fail_fast=False,
        )
        connection.close_callbacks.add(self._on_close)
        connection.reconnect_callbacks.add(self._on_reconnect)
        self._connection = connection
        self._connect_task = asyncio.create_task(self._connect(connection), name="broker-connect")

    async def _connect(self, connection: aio_pika.RobustConnection) -> None:
        await connection.connect(timeout=self._connect_timeout)
        # aio-pika has no callback for the first connect (reconnect_callbacks start with
        # the second link), so mark the link up here, but only if this connection is
        # still ours and still up: it may have dropped or been replaced meanwhile.
        if connection is self._connection and connection.connected.is_set():
            self._mark_up()
            logger.info("broker_connected")

    def _mark_up(self) -> None:
        self._link_up = True
        self._ever_up = True

    def _on_close(self, sender: Any, exc: BaseException | None = None) -> None:
        # aio-pika calls this when the link is lost, but also for every failed reconnect
        # attempt and on our own close(): log only the transition from up to down.
        # A connection we already let go of (close(), then start()) may still call back.
        if sender is not self._connection or self._closing or not self._link_up:
            return
        self._link_up = False
        logger.warning(
            "broker_disconnected",
            error=type(exc).__name__ if exc is not None else None,
            reason=_reason(exc) if exc is not None else None,
            retry_every_seconds=self._reconnect_interval,
        )

    def _on_reconnect(self, sender: Any) -> None:
        if sender is not self._connection or self._closing:
            return
        self._mark_up()
        logger.info("broker_reconnected")

    async def ready(self) -> aio_pika.RobustConnection:
        """Wait, without a time limit, until the link is open; return the connection.

        Waits for a *currently* open link, so a consumer started during an outage gets a
        usable connection once the broker is back. Intended for long-lived users of the
        connection, e.g. the events consumer in a later stage, run as a background task::

            connection = await broker.ready()
            channel = await connection.channel()  # a robust channel
            queue = await channel.declare_queue(exclusive=True)
            await queue.consume(on_message)

        Robust channels, queues and consumers created this way are restored by aio-pika
        after every reconnect, so this setup runs once. The setup itself can still fail
        when the link drops halfway through it: run setup code through `run_setup()`,
        which retries it. Raises RuntimeError if the connection is not started or is
        closed (application shutdown) while waiting.
        """
        while True:
            connection = self._connection
            if connection is None:
                if self._was_closed:
                    raise RuntimeError("the broker connection has been closed")
                raise RuntimeError("BrokerConnection.start() has not been called")
            if connection.is_closed:
                raise RuntimeError("the broker connection has been closed")
            if connection.connected.is_set():
                return connection
            connected = asyncio.ensure_future(connection.connected.wait())
            closed = asyncio.ensure_future(connection.closed())
            try:
                await asyncio.wait({connected, closed}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for waiter in (connected, closed):
                    waiter.cancel()
            if connection.is_closed:
                raise RuntimeError(
                    "the broker connection was closed while the link was down"
                    if self._ever_up
                    else "the broker connection was closed before it was established"
                )

    async def run_setup[T](self, setup: Callable[[aio_pika.RobustConnection], Awaitable[T]]) -> T:
        """Run `setup(connection)` once the link is up; run it again if the link drops.

        For the one-time setup of a long-lived consumer or publisher: open a robust
        channel, declare the topology, start consuming. If the broker goes away halfway
        through (a connection error, a channel that is no longer usable, a connection
        without a transport), the setup runs again from the start once the link is back,
        so write it to be repeatable: declarations are idempotent. Every channel the
        failed attempt opened with `connection.channel()` is closed before the next
        attempt, so aio-pika never restores it (with its declarations and consumers)
        after the reconnect: a failed attempt leaves nothing behind. Use one channel per
        consumed queue, one `run_setup` per channel, and make `consume()` its last step.
        Any other error (e.g. PRECONDITION_FAILED for a queue declared with other
        arguments) is a bug: the attempt's channels are closed and the error propagates
        at once.

            async def setup(connection: aio_pika.RobustConnection) -> None:
                channel = await connection.channel()
                await channel.set_qos(prefetch_count=10)
                topology = await declare_topology(channel)
                await topology.stage_queue(Stage.TEXT).consume(on_message)

            await broker.run_setup(setup)  # e.g. in the worker's main task

        Returns what `setup` returns; from then on aio-pika restores the channel, its
        declarations and its consumers after every reconnect by itself. Raises
        RuntimeError when the connection is closed (shutdown) before the setup
        succeeded; cancel the calling task to stop waiting earlier (the attempt's
        channels are closed then too).
        """
        while True:
            connection = await self.ready()
            opened: list[AbstractRobustChannel] = []
            token = _setup_channels.set(opened)
            try:
                return await setup(connection)
            except BaseException as exc:
                await _close_channels(opened)
                if not isinstance(exc, Exception) or not _is_link_error(exc):
                    raise
                if self._closing or connection.is_closed:
                    raise RuntimeError("the broker connection was closed during the setup") from exc
                logger.warning(
                    "broker_setup_retry",
                    error=type(exc).__name__,
                    reason=_reason(exc),
                    retry_in_seconds=self._reconnect_interval,
                )
            finally:
                _setup_channels.reset(token)
            await asyncio.sleep(self._reconnect_interval)

    async def wait_connected(self, wait_seconds: float) -> bool:
        """Wait up to `wait_seconds` for the link to be up; return whether it is."""
        if self.is_connected:
            return True
        connection = self._connection
        if connection is None or connection.is_closed:
            return False
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(connection.connected.wait(), timeout=wait_seconds)
        return self.is_connected

    async def close(self) -> None:
        """Stop reconnecting and close the connection. Safe to call more than once."""
        self._closing = True
        task, self._connect_task = self._connect_task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        connection, self._connection = self._connection, None
        if connection is not None:
            self._was_closed = True
            # Closing explicitly also stops aio-pika's __del__ from scheduling an
            # un-awaited close() when the object is garbage-collected.
            await connection.close()
