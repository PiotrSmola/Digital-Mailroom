"""The outbox relay against the test database and broker."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator

import aio_pika
import pytest
from aio_pika.abc import AbstractIncomingMessage, AbstractQueue, AbstractRobustConnection
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digital_mailroom.config import Settings
from digital_mailroom.db.models import OutboxMessage
from digital_mailroom.db.session import create_engine, create_session_factory
from digital_mailroom.domain.status import Stage
from digital_mailroom.messaging.connection import BrokerConnection
from digital_mailroom.messaging.messages import (
    JSON_CONTENT_TYPE,
    StageMessage,
    parse_stage_message,
)
from digital_mailroom.messaging.outbox import enqueue, enqueue_stage
from digital_mailroom.messaging.relay import OutboxRelay
from digital_mailroom.messaging.topology import EVENTS_EXCHANGE, declare_topology, stage_queue

Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
async def session_factory(migrated_database: Settings) -> AsyncIterator[Factory]:
    engine = create_engine(migrated_database)
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


@pytest.fixture
async def amqp(settings: Settings) -> AsyncIterator[AbstractRobustConnection]:
    connection = await aio_pika.connect_robust(settings.rabbitmq_url, timeout=10)
    try:
        yield connection
    finally:
        await connection.close()


async def _test_queue(connection: AbstractRobustConnection, routing_key: str) -> AbstractQueue:
    """An exclusive queue bound to `events` with this test's own routing key."""
    channel = await connection.channel()
    topology = await declare_topology(channel)
    queue = await channel.declare_queue(exclusive=True)
    await queue.bind(topology.exchanges[EVENTS_EXCHANGE], routing_key=routing_key)
    return queue


async def _drain(
    queue: AbstractQueue, expected: int, within: float = 15
) -> list[AbstractIncomingMessage]:
    received: list[AbstractIncomingMessage] = []
    deadline = asyncio.get_running_loop().time() + within
    while asyncio.get_running_loop().time() < deadline:
        message = await queue.get(no_ack=True, fail=False)
        if message is None:
            if len(received) >= expected:
                await asyncio.sleep(0.3)  # anything extra (a duplicate) would show up now
                if (extra := await queue.get(no_ack=True, fail=False)) is not None:
                    received.append(extra)
                    continue
                return received
            await asyncio.sleep(0.05)
            continue
        received.append(message)
    return received


async def _rows(factory: Factory) -> list[OutboxMessage]:
    async with factory() as session:
        return list((await session.scalars(select(OutboxMessage).order_by(OutboxMessage.id))).all())


async def test_two_relays_publish_every_row_exactly_once(
    settings: Settings, session_factory: Factory, amqp: AbstractRobustConnection
) -> None:
    routing_key = f"test.relay.{uuid.uuid4().hex}"
    queue = await _test_queue(amqp, routing_key)
    count = 300
    async with session_factory() as session, session.begin():
        for n in range(count):
            await enqueue(
                session, exchange=EVENTS_EXCHANGE, routing_key=routing_key, payload={"n": n}
            )

    brokers = [BrokerConnection(settings.rabbitmq_url) for _ in range(2)]
    relays = [OutboxRelay(session_factory, b, batch_size=10, idle_interval=0.05) for b in brokers]
    stop = asyncio.Event()
    for b in brokers:
        b.start()
    tasks = [asyncio.create_task(relay.run(stop)) for relay in relays]
    try:
        received = await _drain(queue, count)
    finally:
        stop.set()
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=10)
        for b in brokers:
            await b.close()

    numbers = sorted(json.loads(message.body)["n"] for message in received)
    assert numbers == list(range(count))
    assert len({message.message_id for message in received}) == count
    assert sum(relay.published_total for relay in relays) == count
    rows = await _rows(session_factory)
    assert all(row.published_at is not None and row.attempts == 0 for row in rows)


async def test_published_messages_carry_the_row_properties(
    settings: Settings, session_factory: Factory, amqp: AbstractRobustConnection
) -> None:
    channel = await amqp.channel()
    topology = await declare_topology(channel)
    queue = topology.queues[stage_queue(Stage.EXPORT)]
    await queue.purge()
    message = StageMessage(
        version=1, document_id=uuid.uuid4(), stage=Stage.EXPORT, correlation_id=uuid.uuid4()
    )
    async with session_factory() as session, session.begin():
        row = await enqueue_stage(session, message)

    broker = BrokerConnection(settings.rabbitmq_url)
    broker.start()
    try:
        await broker.wait_connected(10)
        relay = OutboxRelay(session_factory, broker)
        assert await relay.run_once() == (1, 1)
        assert await relay.run_once() == (0, 0)  # published once only
    finally:
        await broker.close()

    [received] = await _drain(queue, 1)
    assert parse_stage_message(received.body) == message  # JSONB reorders keys
    assert received.message_id == f"outbox-{row.id}"
    assert received.content_type == JSON_CONTENT_TYPE
    assert received.delivery_mode == aio_pika.DeliveryMode.PERSISTENT
    assert received.correlation_id == str(message.correlation_id)
    await channel.close()


async def test_a_row_that_cannot_be_published_does_not_block_the_others(
    settings: Settings, session_factory: Factory, amqp: AbstractRobustConnection
) -> None:
    routing_key = f"test.relay.{uuid.uuid4().hex}"
    queue = await _test_queue(amqp, routing_key)
    async with session_factory() as session, session.begin():
        # Only possible by bypassing messaging.outbox, which checks the exchange.
        session.add(OutboxMessage(exchange="no-such-exchange", routing_key="x", payload={}))
        await session.flush()
        await enqueue(session, exchange=EVENTS_EXCHANGE, routing_key=routing_key, payload={"n": 1})

    broker = BrokerConnection(settings.rabbitmq_url)
    broker.start()
    try:
        await broker.wait_connected(10)
        relay = OutboxRelay(session_factory, broker)
        assert await relay.run_once() == (2, 1)
        assert await relay.run_once() == (0, 0)  # the bad row is left alone from now on
    finally:
        await broker.close()

    assert len(await _drain(queue, 1)) == 1
    bad, good = await _rows(session_factory)
    assert (bad.published_at, bad.attempts) == (None, 1)
    assert bad.last_error is not None and "no-such-exchange" in bad.last_error
    assert good.published_at is not None


async def test_without_a_broker_the_outbox_is_left_untouched(
    settings: Settings, session_factory: Factory
) -> None:
    async with session_factory() as session, session.begin():
        await enqueue(session, exchange=EVENTS_EXCHANGE, routing_key="test.relay", payload={})
    broker = BrokerConnection(settings.model_copy(update={"rabbitmq_port": 1}).rabbitmq_url)
    broker.start()
    stop = asyncio.Event()
    relay = OutboxRelay(session_factory, broker)
    task = asyncio.create_task(relay.run(stop))
    try:
        await asyncio.sleep(1.5)
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=10)
        await broker.close()

    [row] = await _rows(session_factory)
    assert (row.published_at, row.attempts, row.last_error) == (None, 0, None)
