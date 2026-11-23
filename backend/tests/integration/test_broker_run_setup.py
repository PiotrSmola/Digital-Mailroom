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


@pytest.mark.parametrize("error", [ConnectionResetError("reset"), RuntimeError("a bug")])
async def test_run_setup_closes_the_channels_of_a_failed_attempt(
    settings: Settings, error: Exception
) -> None:
    broker = BrokerConnection(settings.rabbitmq_url, reconnect_interval=0.05)
    broker.start()
    opened: list[aio_pika.abc.AbstractChannel] = []

    async def setup(connection: aio_pika.RobustConnection) -> aio_pika.abc.AbstractChannel:
        channel = await connection.channel()
        opened.append(channel)
        await declare_topology(channel)
        if len(opened) == 1:
            raise error
        return channel

    try:
        if isinstance(error, ConnectionError):
            kept = await asyncio.wait_for(broker.run_setup(setup), timeout=10)
            assert [channel.is_closed for channel in opened] == [True, False]
            assert kept is opened[1]
        else:
            with pytest.raises(RuntimeError, match="a bug"):
                await asyncio.wait_for(broker.run_setup(setup), timeout=10)
            assert [channel.is_closed for channel in opened] == [True]
    finally:
        await broker.close()


async def test_channels_opened_outside_run_setup_are_not_tracked(settings: Settings) -> None:
    broker = BrokerConnection(settings.rabbitmq_url)
    broker.start()
    try:
        connection = await asyncio.wait_for(broker.ready(), timeout=10)
        channel = await connection.channel()

        async def setup(_connection: aio_pika.RobustConnection) -> None:
            raise RuntimeError("a bug")

        with pytest.raises(RuntimeError):
            await broker.run_setup(setup)
        assert not channel.is_closed
    finally:
        await broker.close()
