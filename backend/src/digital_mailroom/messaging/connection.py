"""One long-lived, self-healing RabbitMQ connection per process.

The API opens it at startup and closes it at shutdown. Startup does not wait for the
broker: when RabbitMQ is not reachable yet, the connection keeps retrying in the
background and `/health` reports it as not ready. aio-pika's robust connection then
restores the link (and its channels and consumers) whenever it drops, retrying every
`reconnect_interval` seconds. Later stages reuse the same connection for publishing and
for consumers; see `BrokerConnection.ready()`.

A lost link is logged once (`broker_disconnected`) and its recovery once
(`broker_reconnected`); see digital_mailroom.log for how the client libraries'
per-attempt messages are kept from flooding the logs.
"""

import asyncio
import contextlib
from typing import Any

import aio_pika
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
        # aiormq only reads the heartbeat from the URL query, not from keyword arguments.
        # fail_fast=False: keep retrying the first connect instead of raising, so the
        # process can start before the broker is up.
        connection = aio_pika.RobustConnection(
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
        self._link_up = True
        logger.info("broker_connected")

    def _on_close(self, _sender: Any, exc: BaseException | None = None) -> None:
        # aio-pika calls this when the link is lost, but also for every failed reconnect
        # attempt and on our own close(): log only the transition from up to down.
        if self._closing or not self._link_up:
            return
        self._link_up = False
        logger.warning(
            "broker_disconnected",
            error=type(exc).__name__ if exc is not None else None,
            retry_every_seconds=self._reconnect_interval,
        )

    def _on_reconnect(self, _sender: Any) -> None:
        self._link_up = True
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
        after every reconnect, so this setup runs once. Raises RuntimeError if the
        connection is not started or is closed (application shutdown) while waiting.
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
                raise RuntimeError("the broker connection was closed before it was established")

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
