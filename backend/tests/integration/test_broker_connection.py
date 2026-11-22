"""The shared RabbitMQ connection: lifecycle, background connect and recovery.

A small TCP forwarder sits between the application and the real test broker, so a test can
cut and restore the link without touching RabbitMQ itself.
"""

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from digital_mailroom.api.app import create_app
from digital_mailroom.config import Settings
from digital_mailroom.log import configure_logging
from digital_mailroom.messaging.connection import BrokerConnection


class BrokerProxy:
    """Forward TCP connections to the broker; `stop()` severs them like a network outage."""

    def __init__(self, host: str, port: int) -> None:
        self._target = (host, port)
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        self.port = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()  # stop accepting; Python 3.12+ wait_closed() also waits for clients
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


@pytest.fixture
async def proxy(settings: Settings) -> AsyncIterator[BrokerProxy]:
    forwarder = BrokerProxy(settings.rabbitmq_host, settings.rabbitmq_port)
    await forwarder.start()
    try:
        yield forwarder
    finally:
        await forwarder.stop()


def _via(settings: Settings, port: int) -> Settings:
    return settings.model_copy(update={"rabbitmq_host": "127.0.0.1", "rabbitmq_port": port})


async def _wait_for(predicate: Callable[[], bool], limit_seconds: float) -> bool:
    deadline = time.monotonic() + limit_seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.05)
    return False


async def test_connects_in_the_background_and_closes_cleanly(settings: Settings) -> None:
    broker = BrokerConnection(settings.rabbitmq_url)
    assert not await broker.wait_connected(wait_seconds=0)  # before start(): not connected

    broker.start()
    connection = broker.connection
    assert connection is not None
    assert await broker.wait_connected(wait_seconds=10)
    assert broker.is_connected

    await broker.close()
    assert connection.is_closed
    assert not await broker.wait_connected(wait_seconds=0)
    assert broker.connection is None


async def test_close_is_idempotent_and_safe_before_start(settings: Settings) -> None:
    broker = BrokerConnection(settings.rabbitmq_url)
    await broker.close()

    broker.start()
    await broker.close()
    await broker.close()


async def test_start_twice_keeps_a_single_connection(settings: Settings) -> None:
    broker = BrokerConnection(settings.rabbitmq_url)
    broker.start()
    first = broker.connection
    broker.start()
    try:
        assert broker.connection is first
    finally:
        await broker.close()


async def test_start_does_not_block_when_the_broker_is_down(settings: Settings) -> None:
    broker = BrokerConnection(
        _via(settings, 1).rabbitmq_url, reconnect_interval=0.2, connect_timeout=1
    )
    started = time.monotonic()
    broker.start()
    try:
        assert time.monotonic() - started < 0.5
        assert not broker.is_connected
        assert not await broker.wait_connected(wait_seconds=0.3)
    finally:
        await broker.close()


async def test_connects_once_the_broker_comes_up_late(
    settings: Settings, proxy: BrokerProxy
) -> None:
    await proxy.stop()  # the port is closed: the first connect attempts are refused
    via = _via(settings, proxy.port)
    broker = BrokerConnection(via.rabbitmq_url, reconnect_interval=0.2, connect_timeout=2)
    broker.start()
    try:
        assert not await broker.wait_connected(wait_seconds=0.5)
        await proxy.start()
        assert await broker.wait_connected(wait_seconds=10)
    finally:
        await broker.close()


async def test_wait_connected_is_false_after_close(settings: Settings) -> None:
    broker = BrokerConnection(settings.rabbitmq_url)
    broker.start()
    assert await broker.wait_connected(wait_seconds=10)
    await broker.close()

    assert not await broker.wait_connected(wait_seconds=0.1)


async def test_health_reports_disconnected_quickly_and_recovers(
    settings: Settings, proxy: BrokerProxy
) -> None:
    app: FastAPI = create_app(_via(settings, proxy.port))
    async with app.router.lifespan_context(app):
        broker: BrokerConnection = app.state.broker
        assert await broker.wait_connected(wait_seconds=10)
        connection = broker.connection
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
            assert (await http.get("/health")).status_code == 200

            await proxy.stop()  # the broker "goes down"
            assert await _wait_for(lambda: not broker.is_connected, limit_seconds=10)
            started = time.monotonic()
            response = await http.get("/health")
            elapsed = time.monotonic() - started

            assert response.status_code == 503
            assert response.json()["checks"]["broker"] == {
                "status": "error",
                "error": "disconnected",
            }
            assert response.json()["checks"]["database"]["status"] == "ok"
            assert elapsed < 3.5

            await proxy.start()  # the broker is back; the robust connection restores itself
            assert await _wait_for(lambda: broker.is_connected, limit_seconds=30)
            assert (await http.get("/health")).status_code == 200
            # Same connection object throughout: it healed, nothing new was opened.
            assert broker.connection is connection


async def test_health_requests_reuse_the_one_connection(app: FastAPI) -> None:
    broker: BrokerConnection = app.state.broker
    assert await broker.wait_connected(wait_seconds=10)
    connection = broker.connection
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
        for _ in range(3):
            assert (await http.get("/health")).status_code == 200

    assert broker.connection is connection


async def test_lifespan_shutdown_closes_the_connection(settings: Settings) -> None:
    app: FastAPI = create_app(settings)
    async with app.router.lifespan_context(app):
        broker: BrokerConnection = app.state.broker
        assert await broker.wait_connected(wait_seconds=10)
        connection = broker.connection
        assert connection is not None

    assert connection.is_closed
    assert broker.connection is None
    assert not broker.is_connected


# ------------------------------------------------------------------ heartbeat and back-off


def _heartbeat_timeout(connection: Any) -> int:
    """The heartbeat the live aiormq connection runs with (typed loosely by aio-pika)."""
    timeout: int = connection.transport.connection.heartbeat_timeout
    return timeout


async def test_heartbeat_is_negotiated_with_the_broker(settings: Settings) -> None:
    """aiormq only honours the heartbeat from the URL query; a keyword argument is ignored.

    The negotiated value on the live connection (not just the URL we built) is what counts:
    were the heartbeat passed some other way again, the broker's default (60 s) would win.
    """
    broker = BrokerConnection(settings.rabbitmq_url)
    broker.start()
    try:
        assert await broker.wait_connected(wait_seconds=10)
        connection = broker.connection
        assert connection is not None
        assert connection.url.query["heartbeat"] == "4"
        assert connection.transport is not None
        assert _heartbeat_timeout(connection) == 4
    finally:
        await broker.close()


async def test_heartbeat_is_configurable_and_keeps_other_query_parameters(
    settings: Settings,
) -> None:
    url = f"{settings.rabbitmq_url}?frame_max=131072"
    broker = BrokerConnection(url, heartbeat=7)
    broker.start()
    try:
        assert await broker.wait_connected(wait_seconds=10)
        connection = broker.connection
        assert connection is not None
        assert connection.url.query["heartbeat"] == "7"
        assert connection.url.query["frame_max"] == "131072"
        assert connection.transport is not None
        assert _heartbeat_timeout(connection) == 7
    finally:
        await broker.close()


class AttemptRecorder:
    """A listener that records when each connection attempt arrives, then hangs up."""

    def __init__(self) -> None:
        self.arrivals: list[float] = []
        self.port = 0
        self._server: asyncio.Server | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()

    async def _handle(self, _reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.arrivals.append(time.monotonic())
        writer.close()


async def test_reconnect_attempts_back_off_up_to_the_maximum(settings: Settings) -> None:
    recorder = AttemptRecorder()
    await recorder.start()
    broker = BrokerConnection(
        _via(settings, recorder.port).rabbitmq_url,
        reconnect_interval=0.1,
        max_reconnect_interval=0.4,
        connect_timeout=1,
    )
    broker.start()
    try:
        assert await _wait_for(lambda: len(recorder.arrivals) >= 8, limit_seconds=15)
    finally:
        await broker.close()
        await recorder.stop()

    pairs = zip(recorder.arrivals, recorder.arrivals[1:], strict=False)
    gaps = [later - earlier for earlier, later in pairs]
    # Starts at the minimum interval, grows, and settles at the maximum (no flat 0.1 s hammering).
    assert gaps[0] < 0.25
    assert max(gaps) >= 0.35
    assert gaps[-1] >= 0.35
    assert max(gaps) < 0.9
    assert gaps[-1] > 2 * gaps[0]


async def test_back_off_interval_doubles_and_is_capped(settings: Settings) -> None:
    recorder = AttemptRecorder()
    await recorder.start()
    broker = BrokerConnection(
        _via(settings, recorder.port).rabbitmq_url,
        reconnect_interval=0.05,
        max_reconnect_interval=0.4,
        connect_timeout=1,
    )
    broker.start()
    connection = broker.connection
    assert connection is not None
    seen: list[float] = []
    try:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            interval = connection.reconnect_interval
            if not seen or seen[-1] != interval:
                seen.append(interval)
            await asyncio.sleep(0.01)
    finally:
        await broker.close()
        await recorder.stop()

    assert seen == pytest.approx([0.05, 0.1, 0.2, 0.4])


async def test_back_off_is_reset_once_the_connection_is_up(
    settings: Settings, proxy: BrokerProxy, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("digital_mailroom.messaging.connection._BACKOFF_POLL_SECONDS", 0.05)
    await proxy.stop()
    broker = BrokerConnection(
        _via(settings, proxy.port).rabbitmq_url,
        reconnect_interval=0.05,
        max_reconnect_interval=0.4,
        connect_timeout=1,
    )
    broker.start()
    connection = broker.connection
    assert connection is not None
    try:
        assert await _wait_for(lambda: connection.reconnect_interval >= 0.4, limit_seconds=10)

        await proxy.start()
        assert await broker.wait_connected(wait_seconds=15)
        assert await _wait_for(lambda: connection.reconnect_interval == 0.05, limit_seconds=5)
    finally:
        await broker.close()


async def test_max_interval_below_the_minimum_does_not_shrink_it(settings: Settings) -> None:
    recorder = AttemptRecorder()
    await recorder.start()
    broker = BrokerConnection(
        _via(settings, recorder.port).rabbitmq_url,
        reconnect_interval=0.3,
        max_reconnect_interval=0.1,
        connect_timeout=1,
    )
    broker.start()
    connection = broker.connection
    assert connection is not None
    try:
        await asyncio.sleep(1.0)
        assert connection.reconnect_interval >= 0.3
    finally:
        await broker.close()
        await recorder.stop()


# ----------------------------------------------------------------------------------- ready()


async def test_ready_before_start_is_an_error(settings: Settings) -> None:
    broker = BrokerConnection(settings.rabbitmq_url)

    with pytest.raises(RuntimeError, match="start"):
        await broker.ready()


async def test_ready_returns_the_connection_once_connected(settings: Settings) -> None:
    broker = BrokerConnection(settings.rabbitmq_url)
    broker.start()
    try:
        connection = await asyncio.wait_for(broker.ready(), timeout=10)

        assert connection is broker.connection
        assert not connection.is_closed
        channel = await connection.channel()
        await channel.close()
        # Calling it again after the first connect returns at once.
        assert await asyncio.wait_for(broker.ready(), timeout=1) is connection
    finally:
        await broker.close()


async def test_ready_waits_without_a_time_limit_for_the_first_connect(
    settings: Settings, proxy: BrokerProxy
) -> None:
    await proxy.stop()
    broker = BrokerConnection(
        _via(settings, proxy.port).rabbitmq_url, reconnect_interval=0.1, connect_timeout=1
    )
    broker.start()
    waiter = asyncio.ensure_future(broker.ready())
    try:
        # Much longer than the connect timeout: it keeps waiting instead of giving up.
        done, _ = await asyncio.wait({waiter}, timeout=2.5)
        assert not done

        await proxy.start()
        connection = await asyncio.wait_for(waiter, timeout=30)
        assert connection is broker.connection
        assert broker.is_connected
    finally:
        waiter.cancel()
        await broker.close()


async def test_ready_raises_when_closed_before_the_first_connect(
    settings: Settings, proxy: BrokerProxy
) -> None:
    await proxy.stop()
    broker = BrokerConnection(
        _via(settings, proxy.port).rabbitmq_url, reconnect_interval=0.1, connect_timeout=1
    )
    broker.start()
    waiter = asyncio.ensure_future(broker.ready())
    await asyncio.sleep(0.3)
    assert not waiter.done()

    await broker.close()

    with pytest.raises(RuntimeError, match="closed before"):
        await asyncio.wait_for(waiter, timeout=5)


async def test_ready_does_not_leak_tasks_when_cancelled(
    settings: Settings, proxy: BrokerProxy
) -> None:
    await proxy.stop()
    broker = BrokerConnection(
        _via(settings, proxy.port).rabbitmq_url, reconnect_interval=0.1, connect_timeout=1
    )
    broker.start()
    await asyncio.sleep(0.1)
    before = len(asyncio.all_tasks())
    waiter = asyncio.ensure_future(broker.ready())
    await asyncio.sleep(0.2)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    await asyncio.sleep(0.1)
    try:
        assert len(asyncio.all_tasks()) <= before
    finally:
        await broker.close()


# ------------------------------------------------------------------------ outage log volume


async def test_an_outage_logs_little_and_nothing_below_warning_from_the_client_libraries(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    root = logging.getLogger()
    saved = (list(root.handlers), root.level)
    names = ("aiormq.connection", "aio_pika.robust_connection")
    saved_levels = {name: logging.getLogger(name).level for name in names}
    broker = BrokerConnection(
        _via(settings, 1).rabbitmq_url,
        reconnect_interval=0.1,
        max_reconnect_interval=0.4,
        connect_timeout=1,
    )
    try:
        configure_logging("INFO")
        root.addHandler(caplog.handler)  # configure_logging replaced the root handlers
        caplog.set_level(logging.INFO)
        broker.start()
        await asyncio.sleep(3)
    finally:
        await broker.close()
        root.handlers, root.level = saved
        for name, level in saved_levels.items():
            logging.getLogger(name).setLevel(level)

    from_aiormq = [r for r in caplog.records if r.name == "aiormq.connection"]
    from_aio_pika = [r for r in caplog.records if r.name.startswith("aio_pika")]
    assert from_aiormq == []
    assert all(r.levelno >= logging.WARNING for r in from_aio_pika)
    # Roughly 8 attempts in 3 s at 0.1 -> 0.4 s intervals, one warning each, nothing else.
    assert len(caplog.records) <= 12
