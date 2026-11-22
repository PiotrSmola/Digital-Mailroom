"""One long-lived, self-healing RabbitMQ connection per process.

The API opens it at startup and closes it at shutdown. Startup does not wait for the
broker: when RabbitMQ is not reachable yet, the connection keeps retrying in the
background and `/health` reports it as not ready. After the first successful connect,
aio-pika's robust connection restores the link (and later its channels and consumers)
whenever it drops. Later stages reuse the same connection for publishing and for the
events consumer.
"""

import asyncio
import contextlib

import aio_pika
from yarl import URL

from digital_mailroom.log import get_logger

logger = get_logger(__name__)

DEFAULT_RECONNECT_INTERVAL_SECONDS = 5.0
DEFAULT_CONNECT_TIMEOUT_SECONDS = 5.0


class BrokerConnection:
    def __init__(
        self,
        url: str,
        *,
        reconnect_interval: float = DEFAULT_RECONNECT_INTERVAL_SECONDS,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
    ) -> None:
        self._url = url
        self._reconnect_interval = reconnect_interval
        self._connect_timeout = connect_timeout
        self._connection: aio_pika.RobustConnection | None = None
        self._connect_task: asyncio.Task[None] | None = None

    @property
    def connection(self) -> aio_pika.RobustConnection | None:
        """The underlying robust connection, once created (it may be reconnecting)."""
        return self._connection

    @property
    def is_connected(self) -> bool:
        connection = self._connection
        return connection is not None and not connection.is_closed and connection.connected.is_set()

    def start(self) -> None:
        """Begin connecting in the background. Returns immediately."""
        if self._connection is not None:
            return
        # fail_fast=False: keep retrying the first connect instead of raising, so the
        # process can start before the broker is up.
        self._connection = aio_pika.RobustConnection(
            URL(self._url),
            reconnect_interval=self._reconnect_interval,
            fail_fast=False,
        )
        self._connect_task = asyncio.create_task(
            self._connect(self._connection), name="broker-connect"
        )

    async def _connect(self, connection: aio_pika.RobustConnection) -> None:
        await connection.connect(timeout=self._connect_timeout)
        logger.info("broker_connected")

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
        task, self._connect_task = self._connect_task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        connection, self._connection = self._connection, None
        if connection is not None:
            # Closing explicitly also stops aio-pika's __del__ from scheduling an
            # un-awaited close() when the object is garbage-collected.
            await connection.close()
