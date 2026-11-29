"""REST actions end to end through the outbox relay and the real RabbitMQ.

An action commits its state change and its messages together; the relay then publishes
the `document.status_changed` event (with the fields the WebSocket relies on) and the
stage message of a resumed document, which reaches the stage's queue.
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import aio_pika
import pytest
from aio_pika.abc import AbstractIncomingMessage, AbstractQueue, AbstractRobustConnection
from test_api_rest_support import RestEnv, rest_env

from digital_mailroom.config import Settings
from digital_mailroom.domain.document import DocType
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.messaging.connection import BrokerConnection
from digital_mailroom.messaging.relay import OutboxRelay
from digital_mailroom.messaging.topology import EVENTS_EXCHANGE, declare_topology, stage_queue


@pytest.fixture
async def env(migrated_database: Settings, tmp_path: Path) -> AsyncIterator[RestEnv]:
    async with rest_env(migrated_database, tmp_path) as environment:
        yield environment


@pytest.fixture
async def amqp(settings: Settings) -> AsyncIterator[AbstractRobustConnection]:
    connection = await aio_pika.connect_robust(settings.rabbitmq_url, timeout=10)
    try:
        yield connection
    finally:
        await connection.close()


async def _get(queue: AbstractQueue, within: float = 15) -> AbstractIncomingMessage:
    deadline = asyncio.get_running_loop().time() + within
    while asyncio.get_running_loop().time() < deadline:
        message = await queue.get(no_ack=True, fail=False)
        if message is not None:
            return message
        await asyncio.sleep(0.05)
    raise AssertionError("no message arrived")


async def _publish_outbox(env: RestEnv) -> int:
    broker = BrokerConnection(env.settings.rabbitmq_url)
    broker.start()
    try:
        await broker.wait_connected(10)
        published, _ = await OutboxRelay(env.factory, broker).run_once()
        return published
    finally:
        await broker.close()


async def test_retry_publishes_the_event_and_the_stage_message(
    env: RestEnv, amqp: AbstractRobustConnection
) -> None:
    channel = await amqp.channel()
    topology = await declare_topology(channel)
    events = await channel.declare_queue(exclusive=True)
    await events.bind(topology.exchanges[EVENTS_EXCHANGE], routing_key="document.#")
    extract_queue = await channel.get_queue(stage_queue(Stage.EXTRACT))
    await extract_queue.purge()
    document_id = await env.add_document(
        status=DocumentStatus.FAILED,
        failed_stage=Stage.EXTRACT,
        version=2,
        uploaded_by=env.accounting.id,
    )

    response = await env.http.post(
        f"/api/documents/{document_id}/retry", json={"version": 2}, headers=env.accounting.headers
    )
    assert response.status_code == 202
    assert await _publish_outbox(env) == 2

    event = json.loads((await _get(events)).body)
    assert event["type"] == "document.status_changed"
    assert event["document_id"] == str(document_id)
    assert (event["status"], event["version"]) == ("CLASSIFIED", 3)
    assert (event["department"], event["previous_department"]) == ("accounting", "accounting")
    assert event["uploaded_by"] == str(env.accounting.id)
    stage_message = json.loads((await _get(extract_queue)).body)
    assert stage_message["document_id"] == str(document_id)
    assert (stage_message["stage"], stage_message["attempt"], stage_message["version"]) == (
        "extract",
        1,
        3,
    )
    await extract_queue.purge()


async def test_reclassify_event_carries_the_previous_department(
    env: RestEnv, amqp: AbstractRobustConnection
) -> None:
    channel = await amqp.channel()
    topology = await declare_topology(channel)
    events = await channel.declare_queue(exclusive=True)
    await events.bind(topology.exchanges[EVENTS_EXCHANGE], routing_key="document.status_changed")
    document_id = await env.add_document(doc_type=DocType.INVOICE)  # accounting

    response = await env.http.post(
        f"/api/documents/{document_id}/reclassify",
        json={"docType": "customer_email"},
        headers=env.admin.headers,
    )
    assert response.status_code == 202
    await _publish_outbox(env)

    event = json.loads((await _get(events)).body)
    assert event["document_id"] == str(document_id)
    assert (event["department"], event["previous_department"]) == (
        "customer_service",
        "accounting",
    )
    extract_queue = await channel.get_queue(stage_queue(Stage.EXTRACT))
    await extract_queue.purge()


async def test_a_refused_action_publishes_nothing(env: RestEnv) -> None:
    document_id = await env.add_document(status=DocumentStatus.APPROVED)

    response = await env.http.post(
        f"/api/documents/{document_id}/reject",
        json={"reason": "duplicate", "version": 1},
        headers=env.admin.headers,
    )

    assert response.status_code == 409
    assert await _publish_outbox(env) == 0
    assert uuid.UUID(str(document_id))
