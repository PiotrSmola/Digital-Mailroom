"""The whole pipeline with the `export` stage, end to end, against a stub HTTP receiver.

Real API upload (ASGI), outbox relay, RabbitMQ, stage consumers for every stage with the
real `build_handlers` (provider `fake`), a scratch database, and a small HTTP/1.1 server
on 127.0.0.1 standing in for the accounting system. The receiver checks each request
against docs/webhook.md on its own (signature formula, headers, body shape).

Retries normally wait 5, 30 and 120 s in the `retry.*` queues; the tests move messages
out of those queues at once (as if the TTL had expired), which is the same path.
"""

import asyncio
import contextlib
import hashlib
import hmac
import json
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import aio_pika
import httpx
import pytest
from aio_pika.abc import AbstractRobustConnection
from fastapi import FastAPI
from pydantic import HttpUrl
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_bank_history_support import seed_reviewed_example_accounts

from digital_mailroom.api.app import create_app
from digital_mailroom.config import Settings
from digital_mailroom.db.models import (
    Document,
    Export,
    ExportStatus,
    StageRun,
    ValidationResult,
)
from digital_mailroom.db.session import create_engine, create_session_factory
from digital_mailroom.domain.status import DocumentStatus, Stage, StageOutcome
from digital_mailroom.export.schedule import delivery_id_for
from digital_mailroom.messaging.connection import BrokerConnection
from digital_mailroom.messaging.relay import OutboxRelay
from digital_mailroom.messaging.topology import (
    DEAD_QUEUE,
    PIPELINE_EXCHANGE,
    RETRY_DELAYS_SECONDS,
    declare_topology,
    retry_queue,
    stage_queue,
)
from digital_mailroom.pipeline.actions import retry_document
from digital_mailroom.pipeline.runner import StageRunner
from digital_mailroom.pipeline.stages import build_handlers
from digital_mailroom.pipeline.worker import StageConsumer

EXAMPLES_DIR = Path("/datasets/examples")
APPROVABLE_XML = EXAMPLES_DIR / "invoice" / "ksef_xml" / "0000.xml"
pytestmark = pytest.mark.skipif(
    not APPROVABLE_XML.is_file(), reason="the committed examples are not mounted at /datasets"
)

Factory = async_sessionmaker[AsyncSession]
FINAL = frozenset({DocumentStatus.EXPORTED, DocumentStatus.FAILED, DocumentStatus.NEEDS_REVIEW})


# --------------------------------------------------------------------- the receiver


@dataclass
class Received:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes


@dataclass
class StubReceiver:
    """A minimal HTTP/1.1 server: one request per connection, scripted answers."""

    secret: str
    answers: list[tuple[int, dict[str, Any]]] = field(default_factory=list)
    requests: list[Received] = field(default_factory=list)
    server: asyncio.Server | None = None

    @property
    def url(self) -> str:
        assert self.server is not None
        port = self.server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{port}/api/invoices"

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)

    async def close(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            request_line, *lines = head.decode("latin-1").split("\r\n")
            method, path, _ = request_line.split(" ", 2)
            headers = {
                name.strip().lower(): value.strip()
                for name, _, value in (line.partition(":") for line in lines if line)
            }
            body = await reader.readexactly(int(headers.get("content-length", "0")))
            self.requests.append(Received(method, path, headers, body))
            status, payload = self._answer(headers, body)
            data = json.dumps(payload).encode()
            writer.write(
                f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode()
                + data
            )
            await writer.drain()
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    def _answer(self, headers: dict[str, str], body: bytes) -> tuple[int, dict[str, Any]]:
        # The contract's checks, independently of the sender's code.
        signature = headers.get("x-mailroom-signature", "")
        timestamp = headers.get("x-mailroom-timestamp", "")
        expected = (
            "sha256="
            + hmac.new(
                self.secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256
            ).hexdigest()
        )
        if not timestamp.isdigit() or not hmac.compare_digest(signature, expected):
            return 401, {"code": "signature_invalid"}
        if self.answers:
            return self.answers.pop(0)
        return 201, {"status": "accepted", "invoiceId": len(self.requests)}


# ------------------------------------------------------------------------ the stack


class Stack:
    def __init__(
        self,
        settings: Settings,
        factory: Factory,
        client: httpx.AsyncClient,
        broker: BrokerConnection,
        amqp: AbstractRobustConnection,
    ) -> None:
        self.settings = settings
        self.factory = factory
        self.client = client
        self.amqp = amqp
        self.runner = StageRunner(
            settings=settings,
            session_factory=factory,
            handlers=build_handlers(settings),
            requeue_delay=0.1,
        )
        self.consumer = StageConsumer(broker, self.runner, tuple(Stage), concurrency=4)
        self._stop = asyncio.Event()
        self._tasks: list[asyncio.Task[None]] = []
        self._relay_broker = BrokerConnection(settings.rabbitmq_url, reconnect_interval=0.2)

    async def start(self) -> None:
        await asyncio.wait_for(self.consumer.start(), timeout=10)
        self._relay_broker.start()
        relay = OutboxRelay(
            self.factory, self._relay_broker, idle_interval=0.05, max_idle_interval=0.2
        )
        self._tasks.append(asyncio.create_task(relay.run(self._stop)))
        self._tasks.append(asyncio.create_task(self._expire_retries()))

    async def _expire_retries(self) -> None:
        channel = await self.amqp.channel()
        topology = await declare_topology(channel)
        queues = [topology.queues[retry_queue(delay)] for delay in RETRY_DELAYS_SECONDS]
        pipeline = topology.exchanges[PIPELINE_EXCHANGE]
        while not self._stop.is_set():
            for queue in queues:
                message = await queue.get(no_ack=False, fail=False)
                if message is not None:
                    await pipeline.publish(
                        aio_pika.Message(message.body, content_type=message.content_type),
                        routing_key=message.routing_key or "",
                    )
                    await message.ack()
            await asyncio.sleep(0.05)

    async def close(self) -> None:
        self._stop.set()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(task, timeout=15)
        await self._relay_broker.close()
        await asyncio.wait_for(self.consumer.stop(), timeout=15)

    async def upload(self, data: bytes, name: str = "fv.xml") -> uuid.UUID:
        response = await self.client.post(
            "/api/documents", files={"file": (name, data, "application/xml")}
        )
        assert response.status_code == 202, response.text
        return uuid.UUID(response.json()["id"])

    async def wait(
        self,
        document_id: uuid.UUID,
        done: Callable[[Document], bool] | None = None,
        within: float = 30,
    ) -> Document:
        predicate = done or (lambda document: document.status in FINAL)
        deadline = asyncio.get_running_loop().time() + within
        while True:
            async with self.factory() as session:
                document = await session.get(Document, document_id)
            assert document is not None
            if predicate(document):
                return document
            assert asyncio.get_running_loop().time() < deadline, (
                f"waited {within} s: {document.status} error={document.last_error_code}"
            )
            await asyncio.sleep(0.05)

    async def export(self, document_id: uuid.UUID) -> Export:
        async with self.factory() as session:
            row = await session.scalar(select(Export).where(Export.document_id == document_id))
        assert row is not None
        return row

    async def export_runs(self, document_id: uuid.UUID) -> list[tuple[StageOutcome, int]]:
        async with self.factory() as session:
            rows = await session.scalars(
                select(StageRun)
                .where(StageRun.document_id == document_id, StageRun.stage == Stage.EXPORT)
                .order_by(StageRun.id)
            )
            return [(run.outcome, run.attempt) for run in rows]


@pytest.fixture
async def amqp(settings: Settings) -> AsyncIterator[AbstractRobustConnection]:
    connection = await aio_pika.connect_robust(settings.rabbitmq_url, timeout=10)
    channel = await connection.channel()
    topology = await declare_topology(channel)
    names = [stage_queue(stage) for stage in Stage]
    names += [retry_queue(delay) for delay in RETRY_DELAYS_SECONDS] + [DEAD_QUEUE]
    for name in names:
        await topology.queues[name].purge()
    await channel.close()
    try:
        yield connection
    finally:
        await connection.close()


@pytest.fixture
async def receiver(settings: Settings) -> AsyncIterator[StubReceiver]:
    stub = StubReceiver(secret=settings.webhook_hmac_secret.get_secret_value())
    await stub.start()
    try:
        yield stub
    finally:
        await stub.close()


@pytest.fixture
async def stack(
    migrated_database: Settings,
    tmp_path: Path,
    amqp: AbstractRobustConnection,
    receiver: StubReceiver,
    admin_headers: dict[str, str],
) -> AsyncIterator[Stack]:
    settings = migrated_database.model_copy(
        update={
            "data_dir": tmp_path,
            "examples_dir": EXAMPLES_DIR,
            "llm_provider": "fake",
            "webhook_url": HttpUrl(receiver.url),
            "webhook_timeout": 5.0,
        }
    )
    application: FastAPI = create_app(settings)
    engine = create_engine(settings)
    broker = BrokerConnection(settings.rabbitmq_url, reconnect_interval=0.2)
    broker.start()
    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver", headers=admin_headers
        ) as client:
            current = Stack(settings, create_session_factory(engine), client, broker, amqp)
            await seed_reviewed_example_accounts(current.factory, EXAMPLES_DIR)
            await current.start()
            try:
                yield current
            finally:
                await current.close()
                await broker.close()
                await engine.dispose()


# -------------------------------------------------------------------------- tests


async def test_a_changed_bank_account_is_held_before_export(
    stack: Stack, receiver: StubReceiver
) -> None:
    previous = b"65098128657135216173113632"
    new = b"61109010140000071219812874"
    source = APPROVABLE_XML.read_bytes()
    assert previous in source
    document_id = await stack.upload(source.replace(previous, new))
    document = await stack.wait(document_id, lambda row: row.status is DocumentStatus.NEEDS_REVIEW)
    assert document.final is None and not receiver.requests

    details = await stack.client.post(
        "/graphql",
        json={
            "query": "query Warning($id: ID!) { document(id: $id) { findings { code params } } }",
            "variables": {"id": str(document_id)},
        },
    )
    [warning] = [
        item
        for item in details.json()["data"]["document"]["findings"]
        if item["code"] == "bank_account_changed"
    ]
    assert warning["params"] == {"account": new.decode(), "known_accounts": previous.decode()}

    approved = await stack.client.post(
        f"/api/documents/{document_id}/approve", json={"version": document.version}
    )
    assert approved.status_code == 200, approved.text
    assert (await stack.wait(document_id)).status is DocumentStatus.EXPORTED


async def test_a_new_suppliers_first_invoice_is_not_held(
    stack: Stack, receiver: StubReceiver
) -> None:
    # Forget the human-approved history: the seller of the example is new again.
    async with stack.factory() as session, session.begin():
        await session.execute(delete(Document).where(Document.reviewed_at.is_not(None)))
    document_id = await stack.upload(APPROVABLE_XML.read_bytes())
    document = await stack.wait(document_id)

    assert document.status is DocumentStatus.EXPORTED, document.last_error
    async with stack.factory() as session:
        account = await session.scalar(
            select(ValidationResult).where(
                ValidationResult.document_id == document_id,
                ValidationResult.code == "new_supplier_account",
            )
        )
    assert account is not None and account.passed


async def test_an_uploaded_invoice_reaches_the_accounting_system(
    stack: Stack, receiver: StubReceiver
) -> None:
    document_id = await stack.upload(APPROVABLE_XML.read_bytes())
    document = await stack.wait(document_id)

    assert document.status is DocumentStatus.EXPORTED, document.last_error
    export = await stack.export(document_id)
    assert (export.status, export.http_status, export.attempts) == (ExportStatus.DELIVERED, 201, 1)
    [request] = receiver.requests
    assert (request.method, request.path) == ("POST", "/api/invoices")
    assert request.headers["content-type"] == "application/json"
    assert request.headers["x-mailroom-delivery"] == str(delivery_id_for(document_id))
    body = json.loads(request.body)
    assert body["event"] == "invoice.approved"
    assert body["documentId"] == str(document_id)
    assert body["approvedBy"] is None
    assert body["invoice"]["number"] == "013/09/26"
    assert body["invoice"]["totalGross"] == "4010.00"
    assert body["invoice"]["lines"][0]["vatRate"] == "zw"
    assert body["invoice"]["exemptionBasis"] == "art. 43 ust. 1 pkt 37 ustawy o VAT"
    assert document.final is not None
    assert body["invoice"]["number"] == document.final["number"]
    assert await stack.export_runs(document_id) == [(StageOutcome.OK, 1)]


async def test_a_failing_receiver_is_retried_with_the_same_delivery(
    stack: Stack, receiver: StubReceiver
) -> None:
    receiver.answers = [(503, {"code": "server_error"}), (500, {"code": "server_error"})]
    document_id = await stack.upload(APPROVABLE_XML.read_bytes())
    document = await stack.wait(document_id)

    assert document.status is DocumentStatus.EXPORTED, document.last_error
    export = await stack.export(document_id)
    assert (export.status, export.http_status, export.attempts) == (ExportStatus.DELIVERED, 201, 3)
    assert export.last_error_code == "webhook_server_error"
    assert len(receiver.requests) == 3
    assert {r.headers["x-mailroom-delivery"] for r in receiver.requests} == {
        str(export.delivery_id)
    }
    assert len({r.body for r in receiver.requests}) == 1
    assert await stack.export_runs(document_id) == [
        (StageOutcome.RETRY, 1),
        (StageOutcome.RETRY, 2),
        (StageOutcome.OK, 3),
    ]


async def test_a_refusal_fails_at_export_and_retry_delivers_it(
    stack: Stack, receiver: StubReceiver
) -> None:
    receiver.answers = [(422, {"code": "invalid_payload", "details": {"errors": []}})]
    document_id = await stack.upload(APPROVABLE_XML.read_bytes())
    document = await stack.wait(document_id)

    assert (document.status, document.failed_stage, document.last_error_code) == (
        DocumentStatus.FAILED,
        Stage.EXPORT,
        "webhook_rejected",
    )
    export = await stack.export(document_id)
    assert (export.status, export.http_status, export.attempts) == (ExportStatus.FAILED, 422, 1)

    async with stack.factory() as session, session.begin():
        await retry_document(session, document_id)
    document = await stack.wait(document_id, lambda d: d.status is DocumentStatus.EXPORTED)
    export = await stack.export(document_id)
    assert (export.status, export.http_status, export.attempts) == (ExportStatus.DELIVERED, 201, 2)
    first, second = receiver.requests
    assert first.headers["x-mailroom-delivery"] == second.headers["x-mailroom-delivery"]
    assert first.body == second.body


async def test_an_unreachable_receiver_ends_failed_after_four_attempts(
    stack: Stack, receiver: StubReceiver
) -> None:
    await receiver.close()  # connection refused from now on
    document_id = await stack.upload(APPROVABLE_XML.read_bytes())
    document = await stack.wait(document_id, within=60)

    assert (document.status, document.failed_stage, document.last_error_code) == (
        DocumentStatus.FAILED,
        Stage.EXPORT,
        "webhook_unreachable",
    )
    export = await stack.export(document_id)
    assert (export.status, export.http_status, export.attempts) == (ExportStatus.FAILED, None, 4)
    assert [outcome for outcome, _ in await stack.export_runs(document_id)] == [
        StageOutcome.RETRY,
        StageOutcome.RETRY,
        StageOutcome.RETRY,
        StageOutcome.FAILED,
    ]
