"""The RabbitMQ topology against the test broker."""

import asyncio
import uuid
from collections.abc import AsyncIterator

import aio_pika
import pytest
from aio_pika.abc import AbstractRobustConnection

from digital_mailroom.config import Settings
from digital_mailroom.domain.status import Stage
from digital_mailroom.messaging.messages import JSON_CONTENT_TYPE, StageMessage
from digital_mailroom.messaging.topology import (
    DEAD_QUEUE,
    PIPELINE_EXCHANGE,
    declare_topology,
    retry_exchange_for,
    stage_queue,
    stage_routing_key,
)


@pytest.fixture
async def connection(settings: Settings) -> AsyncIterator[AbstractRobustConnection]:
    conn = await aio_pika.connect_robust(settings.rabbitmq_url, timeout=10)
    try:
        yield conn
    finally:
        await conn.close()


def _message(stage: Stage) -> aio_pika.Message:
    body = StageMessage(
        version=1, document_id=uuid.uuid4(), stage=stage, correlation_id=uuid.uuid4()
    )
    return aio_pika.Message(body.to_json_bytes(), content_type=JSON_CONTENT_TYPE)


async def _get(
    queue: aio_pika.abc.AbstractQueue, within: float, *, no_ack: bool = True
) -> aio_pika.abc.AbstractIncomingMessage:
    deadline = asyncio.get_running_loop().time() + within
    while True:
        message = await queue.get(no_ack=no_ack, fail=False)
        if message is not None:
            return message
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"no message in {queue.name} within {within} s")
        await asyncio.sleep(0.1)


async def test_declaring_twice_is_idempotent_and_routes_by_stage(
    connection: AbstractRobustConnection,
) -> None:
    channel = await connection.channel()
    await declare_topology(channel)
    topology = await declare_topology(channel)  # a second process starting, or a restart
    queue = topology.stage_queue(Stage.CLASSIFY)
    await queue.purge()

    sent = _message(Stage.CLASSIFY)
    await topology.exchanges[PIPELINE_EXCHANGE].publish(
        sent, routing_key=stage_routing_key(Stage.CLASSIFY)
    )

    received = await _get(queue, within=5)
    assert received.body == sent.body
    assert set(topology.queues) >= {stage_queue(stage) for stage in Stage} | {DEAD_QUEUE}
    await channel.close()


async def test_a_rejected_message_is_dead_lettered(connection: AbstractRobustConnection) -> None:
    channel = await connection.channel()
    topology = await declare_topology(channel)
    queue = topology.stage_queue(Stage.EXPORT)
    dead = topology.queues[DEAD_QUEUE]
    await queue.purge()
    await dead.purge()

    sent = _message(Stage.EXPORT)
    await topology.exchanges[PIPELINE_EXCHANGE].publish(
        sent, routing_key=stage_routing_key(Stage.EXPORT)
    )
    message = await _get(queue, within=5, no_ack=False)
    await message.reject(requeue=False)  # e.g. a body the consumer cannot parse

    assert (await _get(dead, within=5)).body == sent.body
    await channel.close()


@pytest.mark.slow
async def test_a_retried_message_returns_to_its_stage_after_the_delay(
    connection: AbstractRobustConnection,
) -> None:
    channel = await connection.channel()
    topology = await declare_topology(channel)
    queue = topology.stage_queue(Stage.VALIDATE)
    await queue.purge()
    retry = retry_exchange_for(1)
    assert retry == "retry.5s"

    sent = _message(Stage.VALIDATE)
    started = asyncio.get_running_loop().time()
    await topology.exchanges[retry].publish(sent, routing_key=stage_routing_key(Stage.VALIDATE))

    received = await _get(queue, within=15)
    waited = asyncio.get_running_loop().time() - started
    assert received.body == sent.body
    assert received.routing_key == stage_routing_key(Stage.VALIDATE)
    assert waited >= 4.5
    await channel.close()
