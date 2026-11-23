"""BrokerConnection.run_setup: consumer setup that survives a link lost halfway through."""

import asyncio

import aio_pika
import pytest
from aiormq.exceptions import ChannelInvalidStateError

from digital_mailroom.config import Settings
from digital_mailroom.messaging.connection import BrokerConnection
from digital_mailroom.messaging.topology import declare_topology


async def test_run_setup_returns_what_the_setup_returns(settings: Settings) -> None:
    broker = BrokerConnection(settings.rabbitmq_url)
    broker.start()

    async def setup(connection: aio_pika.RobustConnection) -> int:
        channel = await connection.channel()
        topology = await declare_topology(channel)
        return len(topology.queues)

    try:
        assert await asyncio.wait_for(broker.run_setup(setup), timeout=10) > 0
    finally:
        await broker.close()


@pytest.mark.parametrize(
    "error",
    [
        ConnectionResetError("reset"),
        ChannelInvalidStateError("channel closed"),
        RuntimeError("Connection was not opened"),
    ],
)
async def test_run_setup_retries_after_a_link_error(
    settings: Settings, error: BaseException
) -> None:
    broker = BrokerConnection(settings.rabbitmq_url, reconnect_interval=0.05)
    broker.start()
    calls = 0

    async def setup(_connection: aio_pika.RobustConnection) -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise error
        return "ready"

    try:
        assert await asyncio.wait_for(broker.run_setup(setup), timeout=10) == "ready"
        assert calls == 2
    finally:
        await broker.close()


async def test_run_setup_does_not_retry_other_errors(settings: Settings) -> None:
    broker = BrokerConnection(settings.rabbitmq_url, reconnect_interval=0.05)
    broker.start()

    async def setup(_connection: aio_pika.RobustConnection) -> None:
        raise RuntimeError("a bug in the setup")

    try:
        with pytest.raises(RuntimeError, match="a bug"):
            await asyncio.wait_for(broker.run_setup(setup), timeout=10)
    finally:
        await broker.close()


async def test_run_setup_after_close_raises(settings: Settings) -> None:
    broker = BrokerConnection(settings.rabbitmq_url)
    broker.start()
    await broker.close()

    async def setup(_connection: aio_pika.RobustConnection) -> None:
        raise AssertionError("must not run")

    with pytest.raises(RuntimeError, match="closed"):
        await broker.run_setup(setup)
