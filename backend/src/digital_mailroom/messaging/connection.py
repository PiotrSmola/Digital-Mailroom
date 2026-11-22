"""One long-lived, self-healing RabbitMQ connection per process.

The API opens it at startup and closes it at shutdown. Startup does not wait for the
broker: when RabbitMQ is not reachable yet, the connection keeps retrying in the
background and `/health` reports it as not ready. After the first successful connect,
aio-pika's robust connection restores the link (and its channels and consumers) whenever
it drops. Later stages reuse the same connection for publishing and for consumers; see
`BrokerConnection.ready()`.

While the broker is unreachable, reconnect attempts back off exponentially (from
`reconnect_interval` up to `max_reconnect_interval`), so an outage does not flood the
logs. Losing the link is still noticed quickly: a short AMQP heartbeat detects a dead
peer (killed container, network partition) within a few heartbeats.
"""

import asyncio
import contextlib

import aio_pika
from yarl import URL

from digital_mailroom.log import get_logger

logger = get_logger(__name__)

DEFAULT_RECONNECT_INTERVAL_SECONDS = 1.0
DEFAULT_MAX_RECONNECT_INTERVAL_SECONDS = 30.0
DEFAULT_CONNECT_TIMEOUT_SECONDS = 5.0
# AMQP heartbeat timeout in seconds. aiormq declares the peer dead after
# (heartbeat + 1) * 3 seconds without traffic: the default 60 s would leave a dead link
# (paused container, network partition) looking healthy for three minutes; 4 s means
# about 15 s. A refused or reset connection (e.g. `docker kill`) is noticed at once.
DEFAULT_HEARTBEAT_SECONDS = 4
_BACKOFF_POLL_SECONDS = 1.0


class BrokerConnection:
    def __init__(
        self,
        url: str,
        *,
        reconnect_interval: float = DEFAULT_RECONNECT_INTERVAL_SECONDS,
        max_reconnect_interval: float = DEFAULT_MAX_RECONNECT_INTERVAL_SECONDS,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
        heartbeat: int = DEFAULT_HEARTBEAT_SECONDS,
    ) -> None:
        self._url = url
        self._min_interval = reconnect_interval
        self._max_interval = max(max_reconnect_interval, reconnect_interval)
        self._connect_timeout = connect_timeout
        self._heartbeat = heartbeat
        self._connection: aio_pika.RobustConnection | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._first_connect: asyncio.Event = asyncio.Event()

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
        # aiormq only reads the heartbeat from the URL query, not from keyword arguments.
        connection = aio_pika.RobustConnection(
            URL(self._url).update_query(heartbeat=self._heartbeat),
            reconnect_interval=self._min_interval,
            fail_fast=False,
        )
        self._connection = connection
        self._tasks = [
            asyncio.create_task(self._connect(connection), name="broker-connect"),
            asyncio.create_task(self._back_off(connection), name="broker-backoff"),
        ]

    async def _connect(self, connection: aio_pika.RobustConnection) -> None:
        await connection.connect(timeout=self._connect_timeout)
        self._first_connect.set()
        logger.info("broker_connected")

    async def _back_off(self, connection: aio_pika.RobustConnection) -> None:
        """Grow aio-pika's retry interval while the link is down; reset it once it is up.

        aio-pika sleeps `reconnect_interval` between attempts and reads the attribute on
        every attempt, so adjusting it here is enough.
        """
        interval = self._min_interval
        while not connection.is_closed:
            if connection.connected.is_set():
                interval = self._min_interval
                connection.reconnect_interval = interval
                await asyncio.sleep(_BACKOFF_POLL_SECONDS)
                continue
            await asyncio.sleep(interval)
            if not connection.connected.is_set():
                interval = min(interval * 2, self._max_interval)
                connection.reconnect_interval = interval

    async def ready(self) -> aio_pika.RobustConnection:
        """Wait, without a time limit, until the first connect has succeeded.

        Intended for long-lived users of the connection, e.g. the events consumer in a
        later stage, started as a background task::

            connection = await broker.ready()
            channel = await connection.channel()  # a robust channel
            queue = await channel.declare_queue(exclusive=True)
            await queue.consume(on_message)

        Robust channels, queues and consumers created this way are restored by aio-pika
        after every reconnect, so this setup runs once. Raises RuntimeError when the
        connection is closed (application shutdown) before it was ever established.
        """
        connection = self._connection
        if connection is None:
            raise RuntimeError("BrokerConnection.start() has not been called")
        closed = asyncio.ensure_future(connection.closed())
        first = asyncio.ensure_future(self._first_connect.wait())
        try:
            await asyncio.wait({closed, first}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in (closed, first):
                waiter.cancel()
        if not self._first_connect.is_set() or connection.is_closed:
            raise RuntimeError("the broker connection was closed before it was established")
        return connection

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
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            if not task.done():
                task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        connection, self._connection = self._connection, None
        if connection is not None:
            # Closing explicitly also stops aio-pika's __del__ from scheduling an
            # un-awaited close() when the object is garbage-collected.
            await connection.close()
