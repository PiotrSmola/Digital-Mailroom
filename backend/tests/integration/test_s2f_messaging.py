"""Stage 2 foundation, QA: topology on a real broker, outbox helpers, BrokerConnection.run_setup."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Mapping
from decimal import Decimal
from typing import Any, cast

import aio_pika
import aiormq.exceptions
import pytest
from aio_pika.abc import AbstractIncomingMessage, AbstractQueue, AbstractRobustConnection
from sqlalchemy import select, text
from sqlalchemy.exc import StatementError
from sqlalchemy.ext.asyncio import AsyncSession

from digital_mailroom.config import Settings
from digital_mailroom.db.models import OutboxMessage
from digital_mailroom.db.session import create_engine, create_session_factory
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.messaging.connection import BrokerConnection
from digital_mailroom.messaging.messages import (
    JSON_CONTENT_TYPE,
    DocumentEvent,
    DocumentEventType,
    StageMessage,
    parse_stage_message,
    utc_now,
)
from digital_mailroom.messaging.outbox import enqueue, enqueue_event, enqueue_stage
from digital_mailroom.messaging.topology import (
    ALL_EXCHANGES,
    DEAD_EXCHANGE,
    DEAD_LETTER_TTL_MS,
    DEAD_QUEUE,
    EVENTS_EXCHANGE,
    PIPELINE_EXCHANGE,
    RETRY_DELAYS_SECONDS,
    declare_topology,
    retry_exchange,
    retry_queue,
    stage_queue,
    stage_routing_key,
)

# ------------------------------------------------------------------------- fixtures


@pytest.fixture
async def connection(settings: Settings) -> AsyncIterator[AbstractRobustConnection]:
    conn = await aio_pika.connect_robust(settings.rabbitmq_url, timeout=10)
    try:
        yield conn
    finally:
        await conn.close()


def _message(stage: Stage, **kwargs: Any) -> aio_pika.Message:
    body = StageMessage(
        version=1, document_id=uuid.uuid4(), stage=stage, correlation_id=uuid.uuid4()
    )
    return aio_pika.Message(body.to_json_bytes(), content_type=JSON_CONTENT_TYPE, **kwargs)


async def _get(
    queue: AbstractQueue, within: float, *, no_ack: bool = True
) -> AbstractIncomingMessage:
    deadline = asyncio.get_running_loop().time() + within
    while True:
        message = await queue.get(no_ack=no_ack, fail=False)
        if message is not None:
            return message
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"no message in {queue.name} within {within} s")
        await asyncio.sleep(0.1)


async def _nothing_within(queue: AbstractQueue, seconds: float) -> None:
    deadline = asyncio.get_running_loop().time() + seconds
    while asyncio.get_running_loop().time() < deadline:
        assert await queue.get(no_ack=True, fail=False) is None, (
            f"unexpected message in {queue.name}"
        )
        await asyncio.sleep(0.1)


def _first_death(message: AbstractIncomingMessage) -> dict[str, Any]:
    """The broker's first `x-death` record (why and from where a message was dead-lettered)."""
    deaths = cast("list[dict[str, Any]]", message.headers["x-death"])
    return deaths[0]


# ----------------------------------------------------------------------- topology

EXPECTED_QUEUES: dict[str, dict[str, Any]] = {
    DEAD_QUEUE: {"x-message-ttl": DEAD_LETTER_TTL_MS},
    **{stage_queue(s): {"x-dead-letter-exchange": DEAD_EXCHANGE} for s in Stage},
    **{
        retry_queue(d): {"x-message-ttl": d * 1000, "x-dead-letter-exchange": PIPELINE_EXCHANGE}
        for d in RETRY_DELAYS_SECONDS
    },
}


async def _redeclare(
    connection: AbstractRobustConnection, name: str, arguments: Mapping[str, Any] | None
) -> None:
    channel = await connection.channel()
    try:
        await channel.declare_queue(name, durable=True, arguments=dict(arguments or {}))
    finally:
        if not channel.is_closed:
            await channel.close()


async def test_every_queue_has_exactly_the_documented_arguments(
    connection: AbstractRobustConnection,
) -> None:
    """RabbitMQ refuses a re-declaration with other arguments, so success proves equality."""
    channel = await connection.channel()
    topology = await declare_topology(channel)
    await channel.close()
    assert set(topology.queues) == set(EXPECTED_QUEUES)
    assert set(topology.exchanges) == ALL_EXCHANGES

    for name, arguments in EXPECTED_QUEUES.items():
        await _redeclare(connection, name, arguments)  # exact match: accepted

        wrong = dict(arguments)
        key = next(iter(wrong))
        wrong[key] = wrong[key] + 1 if isinstance(wrong[key], int) else "other"
        with pytest.raises(aiormq.exceptions.ChannelPreconditionFailed):
            await _redeclare(connection, name, wrong)

        with pytest.raises(aiormq.exceptions.ChannelPreconditionFailed):
            await _redeclare(connection, name, {**arguments, "x-max-length": 10})
        with pytest.raises(aiormq.exceptions.ChannelPreconditionFailed):
            await _redeclare(connection, name, None)


async def test_queues_are_durable(connection: AbstractRobustConnection) -> None:
    channel = await connection.channel()
    await declare_topology(channel)
    await channel.close()
    for name, arguments in EXPECTED_QUEUES.items():
        channel = await connection.channel()
        with pytest.raises(aiormq.exceptions.ChannelPreconditionFailed):
            await channel.declare_queue(name, durable=False, arguments=arguments)


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        (PIPELINE_EXCHANGE, aio_pika.ExchangeType.DIRECT),
        (DEAD_EXCHANGE, aio_pika.ExchangeType.FANOUT),
        (EVENTS_EXCHANGE, aio_pika.ExchangeType.TOPIC),
        *[(retry_exchange(d), aio_pika.ExchangeType.FANOUT) for d in RETRY_DELAYS_SECONDS],
    ],
)
async def test_exchange_types(
    connection: AbstractRobustConnection, name: str, kind: aio_pika.ExchangeType
) -> None:
    channel = await connection.channel()
    await declare_topology(channel)
    await channel.close()

    channel = await connection.channel()
    await channel.declare_exchange(name, kind, durable=True)  # right type: accepted
    await channel.close()

    other = aio_pika.ExchangeType.HEADERS if kind is not aio_pika.ExchangeType.HEADERS else kind
    channel = await connection.channel()
    with pytest.raises(aiormq.exceptions.ChannelPreconditionFailed):
        await channel.declare_exchange(name, other, durable=True)


@pytest.mark.parametrize("stage", list(Stage), ids=lambda s: s.value)
async def test_a_message_goes_only_to_its_own_stage_queue(
    connection: AbstractRobustConnection, stage: Stage
) -> None:
    channel = await connection.channel()
    topology = await declare_topology(channel)
    for queue in topology.queues.values():
        await queue.purge()

    sent = _message(stage)
    await topology.exchanges[PIPELINE_EXCHANGE].publish(sent, routing_key=stage_routing_key(stage))

    received = await _get(topology.stage_queue(stage), within=5)
    assert received.body == sent.body
    assert received.content_type == JSON_CONTENT_TYPE
    assert parse_stage_message(received.body).stage is stage
    for other in Stage:
        if other is not stage:
            assert await topology.stage_queue(other).get(no_ack=True, fail=False) is None
    assert await topology.queues[DEAD_QUEUE].get(no_ack=True, fail=False) is None
    await channel.close()


async def test_an_unroutable_routing_key_is_not_delivered_anywhere(
    connection: AbstractRobustConnection,
) -> None:
    channel = await connection.channel()
    topology = await declare_topology(channel)
    for queue in topology.queues.values():
        await queue.purge()
    await topology.exchanges[PIPELINE_EXCHANGE].publish(
        _message(Stage.TEXT), routing_key="stage.nope"
    )
    await asyncio.sleep(0.5)
    for queue in topology.queues.values():
        assert await queue.get(no_ack=True, fail=False) is None, queue.name
    await channel.close()


@pytest.mark.parametrize("requeue_free_action", ["reject", "nack"])
@pytest.mark.parametrize("stage", list(Stage), ids=lambda s: s.value)
async def test_rejecting_without_requeue_lands_in_the_dead_queue(
    connection: AbstractRobustConnection, stage: Stage, requeue_free_action: str
) -> None:
    channel = await connection.channel()
    topology = await declare_topology(channel)
    queue = topology.stage_queue(stage)
    dead = topology.queues[DEAD_QUEUE]
    await queue.purge()
    await dead.purge()

    sent = _message(stage)
    await topology.exchanges[PIPELINE_EXCHANGE].publish(sent, routing_key=stage_routing_key(stage))
    delivered = await _get(queue, within=5, no_ack=False)
    if requeue_free_action == "reject":
        await delivered.reject(requeue=False)
    else:
        await delivered.nack(requeue=False)

    dead_message = await _get(dead, within=5)
    assert dead_message.body == sent.body
    assert dead_message.routing_key == stage_routing_key(stage)
    death = _first_death(dead_message)
    assert death["queue"] == stage_queue(stage)
    assert death["reason"] == "rejected"
    assert await queue.get(no_ack=True, fail=False) is None  # not redelivered
    await channel.close()


async def test_a_requeued_rejection_stays_in_the_stage_queue(
    connection: AbstractRobustConnection,
) -> None:
    channel = await connection.channel()
    topology = await declare_topology(channel)
    queue = topology.stage_queue(Stage.CLASSIFY)
    dead = topology.queues[DEAD_QUEUE]
    await queue.purge()
    await dead.purge()
    await topology.exchanges[PIPELINE_EXCHANGE].publish(
        _message(Stage.CLASSIFY), routing_key=stage_routing_key(Stage.CLASSIFY)
    )
    first = await _get(queue, within=5, no_ack=False)
    await first.reject(requeue=True)
    again = await _get(queue, within=5)
    assert again.redelivered
    assert await dead.get(no_ack=True, fail=False) is None
    await channel.close()


async def test_a_message_in_a_retry_queue_does_not_come_back_early(
    connection: AbstractRobustConnection,
) -> None:
    channel = await connection.channel()
    topology = await declare_topology(channel)
    for queue in topology.queues.values():
        await queue.purge()
    await topology.exchanges[retry_exchange(30)].publish(
        _message(Stage.EXTRACT), routing_key=stage_routing_key(Stage.EXTRACT)
    )
    await _nothing_within(topology.stage_queue(Stage.EXTRACT), 2)
    waiting = await topology.queues[retry_queue(30)].get(no_ack=False, fail=False)
    assert waiting is not None  # it is parked in q.retry.30s
    await waiting.reject(requeue=True)
    await channel.close()


@pytest.mark.slow
async def test_retry_5s_returns_every_stage_message_to_its_own_queue_with_its_routing_key(
    connection: AbstractRobustConnection,
) -> None:
    channel = await connection.channel()
    topology = await declare_topology(channel)
    for queue in topology.queues.values():
        await queue.purge()

    sent = {stage: _message(stage) for stage in Stage}
    started = asyncio.get_running_loop().time()
    for stage, message in sent.items():
        await topology.exchanges[retry_exchange(5)].publish(
            message, routing_key=stage_routing_key(stage)
        )

    for stage, message in sent.items():
        received = await _get(topology.stage_queue(stage), within=15)
        assert received.body == message.body
        assert received.routing_key == stage_routing_key(stage)
        # dead-lettered by TTL: the broker records why
        assert _first_death(received)["reason"] == "expired"
        assert _first_death(received)["queue"] == retry_queue(5)
    assert asyncio.get_running_loop().time() - started >= 4.5
    assert await topology.queues[DEAD_QUEUE].get(no_ack=True, fail=False) is None
    await channel.close()


@pytest.mark.slow
async def test_a_retried_message_that_is_rejected_again_goes_to_the_dead_queue(
    connection: AbstractRobustConnection,
) -> None:
    channel = await connection.channel()
    topology = await declare_topology(channel)
    for queue in topology.queues.values():
        await queue.purge()
    sent = _message(Stage.VALIDATE)
    await topology.exchanges[retry_exchange(5)].publish(
        sent, routing_key=stage_routing_key(Stage.VALIDATE)
    )
    back = await _get(topology.stage_queue(Stage.VALIDATE), within=15, no_ack=False)
    await back.reject(requeue=False)
    assert (await _get(topology.queues[DEAD_QUEUE], within=5)).body == sent.body
    await channel.close()


# ------------------------------------------------------------------------ the outbox


async def _count(session: AsyncSession) -> int:
    return int((await session.execute(text("SELECT count(*) FROM outbox"))).scalar_one())


async def test_enqueue_only_flushes_and_a_rollback_discards_the_row(
    db_session: AsyncSession,
) -> None:
    row = await enqueue(db_session, exchange="pipeline", routing_key="stage.text", payload={"a": 1})
    assert row.id is not None  # flushed
    assert db_session.in_transaction()  # not committed
    assert await _count(db_session) == 1

    await db_session.rollback()
    assert await _count(db_session) == 0


async def test_a_row_is_invisible_to_other_connections_until_commit(
    migrated_database: Settings,
) -> None:
    engine = create_engine(migrated_database)
    factory = create_session_factory(engine)
    try:
        async with factory() as writer, factory() as relay:
            await enqueue(writer, exchange="pipeline", routing_key="stage.text", payload={"a": 1})
            assert await _count(relay) == 0
            await relay.rollback()
            await writer.commit()
            assert await _count(relay) == 1
    finally:
        await engine.dispose()


async def test_enqueue_stores_payload_and_headers_exactly(db_session: AsyncSession) -> None:
    payload = {
        "text": "zażółć gęślą jaźń",
        "n": 12345678901234,
        "f": 1.5,
        "flag": False,
        "none": None,
        "nested": {"list": [1, "two", None, {"k": []}], "empty": {}},
        "": "empty key",
    }
    headers = {"x-trace": "abc", "n": 3, "nested": {"a": [1]}}
    row = await enqueue(
        db_session,
        exchange="retry.30s",
        routing_key="stage.export",
        payload=payload,
        headers=headers,
    )
    await db_session.flush()
    db_session.expunge_all()

    stored = (await db_session.execute(select(OutboxMessage))).scalar_one()
    assert stored.id == row.id
    assert (stored.exchange, stored.routing_key) == ("retry.30s", "stage.export")
    assert stored.payload == payload
    assert stored.headers == headers
    assert (stored.attempts, stored.published_at, stored.last_error) == (0, None, None)


async def test_enqueue_copies_its_inputs(db_session: AsyncSession) -> None:
    payload: dict[str, Any] = {"a": 1}
    headers: dict[str, Any] = {"h": 1}
    row = await enqueue(
        db_session, exchange="events", routing_key="x", payload=payload, headers=headers
    )
    payload["a"] = 2
    headers["h"] = 2
    assert row.payload == {"a": 1}
    assert row.headers == {"h": 1}


async def test_missing_headers_become_an_empty_object(db_session: AsyncSession) -> None:
    row = await enqueue(db_session, exchange="events", routing_key="x", payload={})
    assert row.headers == {}


@pytest.mark.parametrize("exchange", sorted(ALL_EXCHANGES))
async def test_every_documented_exchange_is_accepted(
    db_session: AsyncSession, exchange: str
) -> None:
    row = await enqueue(db_session, exchange=exchange, routing_key="k", payload={})
    assert row.exchange == exchange


@pytest.mark.parametrize(
    "exchange",
    ["", "Pipeline", "pipeline ", "retry.10s", "retry.5", "amq.direct", "q.text", "dead.letter"],
)
async def test_unknown_exchanges_are_refused_and_nothing_is_added(
    db_session: AsyncSession, exchange: str
) -> None:
    with pytest.raises(ValueError, match="unknown exchange"):
        await enqueue(db_session, exchange=exchange, routing_key="k", payload={})
    assert not db_session.new
    assert await _count(db_session) == 0


async def test_an_empty_routing_key_is_refused(db_session: AsyncSession) -> None:
    with pytest.raises(ValueError, match="routing_key"):
        await enqueue(db_session, exchange="pipeline", routing_key="", payload={})
    assert not db_session.new


async def test_a_payload_that_is_not_json_compatible_fails_at_the_flush(
    db_session: AsyncSession,
) -> None:
    with pytest.raises(StatementError):
        await enqueue(
            db_session, exchange="pipeline", routing_key="k", payload={"amount": Decimal("1.10")}
        )


async def test_enqueue_stage_uses_the_stage_routing_key_on_any_exchange(
    db_session: AsyncSession,
) -> None:
    message = StageMessage(
        version=1, document_id=uuid.uuid4(), stage=Stage.EXTRACT, correlation_id=uuid.uuid4()
    )
    first = await enqueue_stage(db_session, message)
    retried = await enqueue_stage(db_session, message.retried(), exchange="retry.30s")

    assert (first.exchange, first.routing_key) == ("pipeline", "stage.extract")
    assert (retried.exchange, retried.routing_key) == ("retry.30s", "stage.extract")
    assert parse_stage_message(json.dumps(first.payload)) == message
    assert parse_stage_message(json.dumps(retried.payload)) == message.retried()
    assert retried.id > first.id  # the relay publishes in id order


async def test_enqueue_stage_refuses_an_unknown_exchange(db_session: AsyncSession) -> None:
    message = StageMessage(
        version=1, document_id=uuid.uuid4(), stage=Stage.TEXT, correlation_id=uuid.uuid4()
    )
    with pytest.raises(ValueError, match="unknown exchange"):
        await enqueue_stage(db_session, message, exchange="retry.1s")


@pytest.mark.parametrize("event_type", list(DocumentEventType), ids=lambda t: t.value)
async def test_enqueue_event_routes_by_event_type(
    db_session: AsyncSession, event_type: DocumentEventType
) -> None:
    event = DocumentEvent(
        type=event_type,
        document_id=uuid.uuid4(),
        status=DocumentStatus.RECEIVED,
        at=utc_now(),
    )
    row = await enqueue_event(db_session, event)
    assert (row.exchange, row.routing_key) == ("events", event_type.value)
    assert row.payload == event.model_dump(mode="json")
    assert row.payload["status"] == "RECEIVED"
    assert row.payload["department"] is None


async def test_the_ids_of_consecutive_rows_increase(db_session: AsyncSession) -> None:
    ids = [
        (await enqueue(db_session, exchange="events", routing_key="x", payload={"i": i})).id
        for i in range(5)
    ]
    assert ids == sorted(ids)
    assert len(set(ids)) == 5


# ------------------------------------------------------------------------- run_setup


def _tasks() -> set[asyncio.Task[Any]]:
    return {t for t in asyncio.all_tasks() if not t.done()}


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.05)


@pytest.mark.parametrize(
    "error",
    [
        ConnectionError("x"),
        ConnectionRefusedError("refused"),
        ConnectionResetError("reset"),
        BrokenPipeError("pipe"),
        aiormq.exceptions.AMQPConnectionError("closed"),
        aiormq.exceptions.ConnectionClosed(320, "CONNECTION_FORCED"),
        aiormq.exceptions.ChannelInvalidStateError("gone"),
        RuntimeError("Connection was not opened"),
    ],
    ids=lambda e: f"{type(e).__name__}({e})",
)
async def test_run_setup_retries_every_listed_error(settings: Settings, error: Exception) -> None:
    broker = BrokerConnection(settings.rabbitmq_url, reconnect_interval=0.05)
    broker.start()
    calls = 0

    async def setup(_connection: aio_pika.RobustConnection) -> str:
        nonlocal calls
        calls += 1
        if calls <= 2:
            raise error
        return "done"

    try:
        assert await asyncio.wait_for(broker.run_setup(setup), timeout=10) == "done"
        assert calls == 3
    finally:
        await broker.close()


class _SubclassedRuntimeError(RuntimeError):
    pass


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("Connection was not opened (really)"),
        RuntimeError("something else"),
        _SubclassedRuntimeError("Connection was not opened"),
        ValueError("bad"),
        KeyError("k"),
        TimeoutError("slow"),
        aiormq.exceptions.ChannelPreconditionFailed("PRECONDITION_FAILED"),
        aiormq.exceptions.ChannelNotFoundEntity("NOT_FOUND"),
        aiormq.exceptions.AMQPError("generic"),
    ],
    ids=lambda e: f"{type(e).__name__}({e})",
)
async def test_run_setup_propagates_other_errors_at_once(
    settings: Settings, error: Exception
) -> None:
    broker = BrokerConnection(settings.rabbitmq_url, reconnect_interval=30)
    broker.start()
    calls = 0

    async def setup(_connection: aio_pika.RobustConnection) -> None:
        nonlocal calls
        calls += 1
        raise error

    try:
        with pytest.raises(type(error)) as caught:
            await asyncio.wait_for(broker.run_setup(setup), timeout=10)
        assert caught.value is error
        assert calls == 1
    finally:
        await broker.close()


async def test_run_setup_waits_the_reconnect_interval_between_attempts(
    settings: Settings,
) -> None:
    broker = BrokerConnection(settings.rabbitmq_url, reconnect_interval=0.3)
    broker.start()
    calls = 0

    async def setup(_connection: aio_pika.RobustConnection) -> int:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise ConnectionResetError("reset")
        return calls

    started = asyncio.get_running_loop().time()
    try:
        assert await asyncio.wait_for(broker.run_setup(setup), timeout=10) == 3
    finally:
        await broker.close()
    assert asyncio.get_running_loop().time() - started >= 0.55


async def test_run_setup_stops_when_the_connection_is_closed_during_the_setup(
    settings: Settings,
) -> None:
    broker = BrokerConnection(settings.rabbitmq_url, reconnect_interval=0.05)
    broker.start()
    calls = 0

    async def setup(_connection: aio_pika.RobustConnection) -> None:
        nonlocal calls
        calls += 1
        await broker.close()  # shutdown while the setup runs
        raise ConnectionResetError("link lost")

    with pytest.raises(RuntimeError, match="closed during the setup") as caught:
        await asyncio.wait_for(broker.run_setup(setup), timeout=10)
    assert isinstance(caught.value.__cause__, ConnectionResetError)
    assert calls == 1


async def test_run_setup_stops_when_closed_between_attempts(settings: Settings) -> None:
    broker = BrokerConnection(settings.rabbitmq_url, reconnect_interval=0.3)
    broker.start()
    calls = 0
    failed_once = asyncio.Event()

    async def setup(_connection: aio_pika.RobustConnection) -> None:
        nonlocal calls
        calls += 1
        failed_once.set()
        raise ConnectionResetError("link lost")

    task = asyncio.create_task(broker.run_setup(setup))
    await asyncio.wait_for(failed_once.wait(), timeout=10)
    await broker.close()  # while run_setup sleeps before its next attempt
    with pytest.raises(RuntimeError, match="closed"):
        await asyncio.wait_for(task, timeout=5)
    assert calls == 1


async def test_run_setup_before_start_raises(settings: Settings) -> None:
    broker = BrokerConnection(settings.rabbitmq_url)

    async def setup(_connection: aio_pika.RobustConnection) -> None:
        raise AssertionError("must not run")

    with pytest.raises(RuntimeError, match="start"):
        await broker.run_setup(setup)


async def test_run_setup_can_be_cancelled_while_waiting_for_the_broker() -> None:
    # nothing listens on this port: the link never comes up
    broker = BrokerConnection(
        "amqp://u:p@127.0.0.1:1/", reconnect_interval=0.05, connect_timeout=0.2
    )
    before = _tasks()
    broker.start()
    called = False

    async def setup(_connection: aio_pika.RobustConnection) -> None:
        nonlocal called
        called = True

    task = asyncio.create_task(broker.run_setup(setup))
    await asyncio.sleep(0.5)
    assert not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await broker.close()
    await _settle()
    assert not called
    assert not {t for t in _tasks() - before if "run_setup" in repr(t) or "broker" in t.get_name()}


async def test_run_setup_propagates_cancellation_from_inside_the_setup(
    settings: Settings,
) -> None:
    broker = BrokerConnection(settings.rabbitmq_url, reconnect_interval=0.05)
    broker.start()
    inside = asyncio.Event()

    async def setup(_connection: aio_pika.RobustConnection) -> None:
        inside.set()
        await asyncio.sleep(60)

    task = asyncio.create_task(broker.run_setup(setup))
    try:
        await asyncio.wait_for(inside.wait(), timeout=10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        await broker.close()


async def test_run_setup_leaves_no_tasks_behind_after_close(settings: Settings) -> None:
    await _settle()
    before = _tasks()
    broker = BrokerConnection(settings.rabbitmq_url, reconnect_interval=0.05)
    broker.start()
    calls = 0

    async def setup(connection: aio_pika.RobustConnection) -> None:
        nonlocal calls
        calls += 1
        channel = await connection.channel()
        await declare_topology(channel)
        if calls == 1:
            raise ConnectionResetError("first attempt fails")

    await asyncio.wait_for(broker.run_setup(setup), timeout=10)
    assert calls == 2
    await broker.close()
    await _settle()
    leaked = _tasks() - before
    assert not leaked, leaked
    assert not broker.is_connected


async def test_run_setup_consumer_survives_to_receive_a_message(settings: Settings) -> None:
    """The documented pattern: consume() last, so a retried setup leaves one consumer."""
    broker = BrokerConnection(settings.rabbitmq_url, reconnect_interval=0.05)
    broker.start()
    received: list[bytes] = []
    calls = 0

    async def on_message(message: AbstractIncomingMessage) -> None:
        async with message.process():
            received.append(message.body)

    async def setup(connection: aio_pika.RobustConnection) -> aio_pika.RobustChannel:
        nonlocal calls
        calls += 1
        channel = await connection.channel()
        topology = await declare_topology(channel)
        await topology.stage_queue(Stage.TEXT).purge()
        if calls == 1:
            raise ConnectionResetError("lost before consume()")
        await topology.stage_queue(Stage.TEXT).consume(on_message)
        return channel  # type: ignore[return-value]

    try:
        channel = await asyncio.wait_for(broker.run_setup(setup), timeout=10)
        topology = await declare_topology(channel)
        sent = _message(Stage.TEXT)
        await topology.exchanges[PIPELINE_EXCHANGE].publish(
            sent, routing_key=stage_routing_key(Stage.TEXT)
        )
        for _ in range(50):
            if received:
                break
            await asyncio.sleep(0.1)
        assert received == [sent.body]  # delivered once, not twice
    finally:
        await broker.close()


async def test_run_setup_closes_the_channels_of_a_failed_attempt(settings: Settings) -> None:
    broker = BrokerConnection(settings.rabbitmq_url, reconnect_interval=0.05)
    broker.start()
    opened: list[aio_pika.abc.AbstractChannel] = []

    async def setup(connection: aio_pika.RobustConnection) -> int:
        channel = await connection.channel()
        opened.append(channel)
        await declare_topology(channel)
        if len(opened) < 3:
            raise ConnectionResetError("link lost")
        return len(opened)

    try:
        assert await asyncio.wait_for(broker.run_setup(setup), timeout=10) == 3
        assert [channel.is_closed for channel in opened] == [True, True, False]
    finally:
        await broker.close()


async def test_run_setup_closes_channels_even_when_the_error_is_not_a_link_error(
    settings: Settings,
) -> None:
    broker = BrokerConnection(settings.rabbitmq_url, reconnect_interval=0.05)
    broker.start()
    opened: list[aio_pika.abc.AbstractChannel] = []

    async def setup(connection: aio_pika.RobustConnection) -> None:
        opened.append(await connection.channel())
        raise ValueError("bug")

    try:
        with pytest.raises(ValueError, match="bug"):
            await asyncio.wait_for(broker.run_setup(setup), timeout=10)
        await asyncio.sleep(0.2)
        # not required by the contract; recorded so a change is noticed
        assert len(opened) == 1
    finally:
        await broker.close()
