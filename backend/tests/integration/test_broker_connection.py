"""The shared RabbitMQ connection: lifecycle, background connect and recovery.

A small TCP forwarder sits between the application and the real test broker, so a test can
cut and restore the link without touching RabbitMQ itself.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Callable

import httpx
import pytest
from fastapi import FastAPI

from digital_mailroom.api.app import create_app
from digital_mailroom.config import Settings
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
