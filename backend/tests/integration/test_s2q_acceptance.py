"""Stage 2 acceptance, end to end: real API, outbox relay, broker, workers and handlers.

Everything runs in this event loop against the throwaway PostgreSQL and RabbitMQ of
compose.test.yaml: `POST /api/documents` (ASGI, no network hop), `OutboxRelay`,
`StageConsumer` with the real `build_handlers` (provider `fake`, the committed examples as
manifest) and a scratch database with a temporary DATA_DIR.

Covers the plan's "after stage 2" list: upload -> APPROVED; a defective XML -> NEEDS_REVIEW
with the right findings; a file the fake provider does not know -> NEEDS_REVIEW (never
FAILED); corrupt files; duplicates (HTTP 409, stale and duplicate stage messages); a
relay killed after a committed success and after a committed error; two relays; the
reclassification clearing later findings and data.
"""

import asyncio
import contextlib
import hashlib
import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import aio_pika
import httpx
import pytest
from aio_pika.abc import AbstractIncomingMessage, AbstractRobustConnection
from fastapi import FastAPI
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_bank_history_support import seed_reviewed_example_accounts

from digital_mailroom.api.app import create_app
from digital_mailroom.config import Settings
from digital_mailroom.db.models import (
    Department,
    Document,
    OutboxMessage,
    StageRun,
    ValidationResult,
)
from digital_mailroom.db.session import create_engine, create_session_factory
from digital_mailroom.domain.document import ContentKind, DocType, FieldState
from digital_mailroom.domain.status import DocumentStatus, Stage, StageOutcome
from digital_mailroom.messaging.connection import BrokerConnection
from digital_mailroom.messaging.messages import StageMessage
from digital_mailroom.messaging.outbox import enqueue_stage
from digital_mailroom.messaging.relay import OutboxRelay
from digital_mailroom.messaging.topology import (
    DEAD_QUEUE,
    PIPELINE_EXCHANGE,
    RETRY_DELAYS_SECONDS,
    declare_topology,
    retry_queue,
    stage_queue,
)
from digital_mailroom.pipeline.actions import reclassify_document
from digital_mailroom.pipeline.runner import StageRunner
from digital_mailroom.pipeline.stages import build_handlers
from digital_mailroom.pipeline.worker import StageConsumer

EXAMPLES_DIR = Path("/datasets/examples")
pytestmark = pytest.mark.skipif(
    not (EXAMPLES_DIR / "manifest.jsonl").exists(),
    reason="the committed examples are not mounted at /datasets/examples",
)

Factory = async_sessionmaker[AsyncSession]
PIPELINE_STAGES = (Stage.TEXT, Stage.CLASSIFY, Stage.EXTRACT, Stage.VALIDATE)
TERMINAL = frozenset({DocumentStatus.APPROVED, DocumentStatus.NEEDS_REVIEW, DocumentStatus.FAILED})
ORG_NIP = "5832741092"
OTHER_VALID_NIP = "5260250274"


# ------------------------------------------------------------------------ test data


def _manifest() -> list[dict[str, Any]]:
    lines = (EXAMPLES_DIR / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def _example(path: str) -> bytes:
    return (EXAMPLES_DIR / path).read_bytes()


def _approvable_xml(number: str = "013/09/26", **replacements: str) -> bytes:
    """Example XML 0000 (our buyer, adds up) with its number changed, plus replacements."""
    xml = _example("invoice/ksef_xml/0000.xml").decode("utf-8")
    xml = xml.replace("<P_2>013/09/26</P_2>", f"<P_2>{number}</P_2>")
    for old, new in replacements.items():
        assert old in xml, old
        xml = xml.replace(old, new)
    return xml.encode("utf-8")


def minimal_pdf(lines: list[str]) -> bytes:
    """A one-page PDF whose text layer is `lines` (ASCII only), written by hand."""

    def escape(line: str) -> str:
        return line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    stream = "BT /F1 12 Tf 50 780 Td 16 TL " + " ".join(f"({escape(x)}) Tj T*" for x in lines)
    stream += " ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(out)


def _unknown_invoice_pdf() -> bytes:
    return minimal_pdf(
        [
            "Faktura VAT nr ZZ/777/2099",
            "Sprzedawca: Nieznana Firma Sp. z o.o., NIP 5260250274",
            "Nabywca: Centrum Szkolen Zawodowych Wektra",
            f"Unique marker {uuid.uuid4().hex}",
        ]
    )


# ------------------------------------------------------------------------- fixtures


@pytest.fixture
async def amqp(settings: Settings) -> AsyncIterator[AbstractRobustConnection]:
    """A plain connection for the test itself; every pipeline queue starts empty."""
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


async def _queue_depth(connection: AbstractRobustConnection, name: str) -> int:
    channel = await connection.channel()
    try:
        queue = await channel.declare_queue(name, passive=True)
        return int(queue.declaration_result.message_count or 0)
    finally:
        await channel.close()


async def _take_all(
    connection: AbstractRobustConnection, name: str
) -> list[AbstractIncomingMessage]:
    channel = await connection.channel()
    try:
        queue = await channel.declare_queue(name, passive=True)
        found: list[AbstractIncomingMessage] = []
        while (message := await queue.get(no_ack=True, fail=False)) is not None:
            found.append(message)
        return found
    finally:
        await channel.close()


class Stack:
    """The API and the pipeline processes of one test, all in this event loop."""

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
        self.broker = broker
        self.amqp = amqp
        self.runner = StageRunner(
            settings=settings,
            session_factory=factory,
            handlers=build_handlers(settings),
            requeue_delay=0.1,
        )
        self.consumer = StageConsumer(broker, self.runner, PIPELINE_STAGES, concurrency=4)
        self._workers_started = False
        self._stop = asyncio.Event()
        self._relay_tasks: list[asyncio.Task[None]] = []
        self._relay_brokers: list[BrokerConnection] = []
        self.relays: list[OutboxRelay] = []
        self._expire: asyncio.Task[None] | None = None

    async def start_workers(self) -> None:
        await asyncio.wait_for(self.consumer.start(), timeout=10)
        self._workers_started = True

    async def start_relays(self, count: int = 1, *, batch_size: int = 100) -> None:
        for _ in range(count):
            broker = BrokerConnection(self.settings.rabbitmq_url, reconnect_interval=0.2)
            broker.start()
            relay = OutboxRelay(
                self.factory,
                broker,
                batch_size=batch_size,
                idle_interval=0.05,
                max_idle_interval=0.2,
            )
            self._relay_brokers.append(broker)
            self.relays.append(relay)
            self._relay_tasks.append(asyncio.create_task(relay.run(self._stop)))

    async def stop_relays(self) -> None:
        self._stop.set()
        if self._relay_tasks:
            await asyncio.wait_for(asyncio.gather(*self._relay_tasks), timeout=15)
        for broker in self._relay_brokers:
            await broker.close()
        self._relay_tasks, self._relay_brokers = [], []
        self._stop = asyncio.Event()

    async def relay_pass(self) -> tuple[int, int]:
        """A relay process that starts, publishes what is pending once and dies."""
        broker = BrokerConnection(self.settings.rabbitmq_url, reconnect_interval=0.2)
        broker.start()
        try:
            await broker.wait_connected(10)
            return await OutboxRelay(self.factory, broker).run_once()
        finally:
            await broker.close()

    def expire_retries_at_once(self) -> None:
        """Move messages out of the retry queues now (as if their TTL had expired)."""
        self._expire = asyncio.create_task(self._expire_loop())

    async def _expire_loop(self) -> None:
        channel = await self.amqp.channel()
        topology = await declare_topology(channel)
        queues = [topology.queues[retry_queue(delay)] for delay in RETRY_DELAYS_SECONDS]
        pipeline = topology.exchanges[PIPELINE_EXCHANGE]
        while True:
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
        if self._expire is not None:
            self._expire.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._expire
        await self.stop_relays()
        if self._workers_started:
            await asyncio.wait_for(self.consumer.stop(), timeout=15)

    # ------------------------------------------------------------------------ helpers

    async def upload(
        self, name: str, data: bytes, content_type: str = "application/octet-stream"
    ) -> httpx.Response:
        return await self.client.post("/api/documents", files={"file": (name, data, content_type)})

    async def accept(self, name: str, data: bytes) -> uuid.UUID:
        response = await self.upload(name, data)
        assert response.status_code == 202, response.text
        return uuid.UUID(response.json()["id"])

    async def document(self, document_id: uuid.UUID) -> Document:
        async with self.factory() as session:
            document = await session.get(Document, document_id)
        assert document is not None
        return document

    async def wait(
        self, document_id: uuid.UUID, done: Any = None, *, within: float = 30
    ) -> Document:
        """Wait until `done(document)` (default: a terminal status of the pipeline)."""
        predicate = done or (lambda d: d.status in TERMINAL)
        deadline = asyncio.get_running_loop().time() + within
        while True:
            document = await self.document(document_id)
            if predicate(document):
                return document
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError(
                    f"waited {within} s: {document.status} v{document.version} "
                    f"error={document.last_error_code}"
                )
            await asyncio.sleep(0.05)

    async def findings(
        self, document_id: uuid.UUID, stage: Stage | None = None
    ) -> list[ValidationResult]:
        statement = select(ValidationResult).where(ValidationResult.document_id == document_id)
        if stage is not None:
            statement = statement.where(ValidationResult.stage == stage)
        async with self.factory() as session:
            return list(await session.scalars(statement.order_by(ValidationResult.id)))

    async def failed(self, document_id: uuid.UUID, stage: Stage) -> set[tuple[str, str | None]]:
        rows = await self.findings(document_id, stage)
        return {
            (row.code, row.field) for row in rows if not row.passed and row.code != "field_state"
        }

    async def runs(self, document_id: uuid.UUID) -> list[tuple[Stage, StageOutcome, int]]:
        async with self.factory() as session:
            rows = await session.scalars(
                select(StageRun).where(StageRun.document_id == document_id).order_by(StageRun.id)
            )
            return [(run.stage, run.outcome, run.attempt) for run in rows]

    async def outbox(self, *, unpublished_only: bool = False) -> list[OutboxMessage]:
        statement = select(OutboxMessage).order_by(OutboxMessage.id)
        if unpublished_only:
            statement = statement.where(OutboxMessage.published_at.is_(None))
        async with self.factory() as session:
            return list(await session.scalars(statement))

    async def wait_outbox_drained(self, seconds: float = 20) -> None:
        """Wait until every outbox row is published (the last events commit with the status)."""
        deadline = asyncio.get_running_loop().time() + seconds
        while pending := await self.outbox(unpublished_only=True):
            assert asyncio.get_running_loop().time() < deadline, (
                f"the outbox was not drained in {seconds}s: "
                f"{[(r.exchange, r.attempts) for r in pending]}"
            )
            await asyncio.sleep(0.1)


@pytest.fixture
async def empty_stack(
    migrated_database: Settings,
    tmp_path: Path,
    amqp: AbstractRobustConnection,
    admin_headers: dict[str, str],
) -> AsyncIterator[Stack]:
    settings = migrated_database.model_copy(
        update={"data_dir": tmp_path, "examples_dir": EXAMPLES_DIR, "llm_provider": "fake"}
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
            try:
                yield current
            finally:
                await current.close()
                await broker.close()
                await engine.dispose()


@pytest.fixture
async def stack(empty_stack: Stack) -> Stack:
    await seed_reviewed_example_accounts(empty_stack.factory, EXAMPLES_DIR)
    return empty_stack


@pytest.fixture
async def running(stack: Stack) -> Stack:
    """The stack with workers and one relay running."""
    await stack.start_workers()
    await stack.start_relays(1)
    return stack


# ------------------------------------------------------------- the plan's acceptance


@pytest.mark.parametrize(
    "entry",
    [e for e in _manifest() if e["doc_type"] == "invoice"],
    ids=lambda e: str(e["path"]),
)
async def test_example_uploads_end_to_end(running: Stack, entry: dict[str, Any]) -> None:
    """The committed examples: KSeF XML is approved, so are the PDFs (every value is in
    their text layer); a photo is approved unless Tesseract misread a value, which is
    then `uncertain` and goes to a person. Nothing fails."""
    expected = entry["expected"]
    document_id = await running.accept(Path(entry["path"]).name, _example(entry["path"]))
    document = await running.wait(document_id)

    assert document.doc_type is DocType.INVOICE
    assert document.department is Department.ACCOUNTING
    assert document.last_error_code is None
    assert document.extracted is not None
    assert document.extracted["number"] == expected["number"]
    assert document.extracted["total_gross"] == expected["total_gross"]
    runs = await running.runs(document_id)
    assert [(stage, outcome) for stage, outcome, _ in runs] == [
        (stage, StageOutcome.OK) for stage in PIPELINE_STAGES
    ]
    failed = [row for row in await running.findings(document_id, Stage.VALIDATE) if not row.passed]
    if entry["form"] in ("ksef_xml", "pdf"):
        assert document.status is DocumentStatus.APPROVED
        assert document.content_kind is (
            ContentKind.XML if entry["form"] == "ksef_xml" else ContentKind.TEXT
        )
        assert document.final == document.extracted
        assert failed == []
    else:
        assert document.content_kind is ContentKind.IMAGE
        assert document.source_text is not None and expected["number"] in document.source_text
        assert {row.field_state for row in failed} <= {FieldState.UNCERTAIN}
        if failed:
            assert document.status is DocumentStatus.NEEDS_REVIEW
            assert document.final is None
        else:
            assert document.status is DocumentStatus.APPROVED


@pytest.mark.parametrize(
    ("replacements", "expected_failed"),
    [
        pytest.param(
            {f"<NIP>{ORG_NIP}</NIP>": f"<NIP>{OTHER_VALID_NIP}</NIP>"},
            {("buyer_organization", "buyer.nip")},
            id="buyer-is-somebody-else",
        ),
        pytest.param(
            {f"<NIP>{ORG_NIP}</NIP>": "<NIP>5832741093</NIP>"},
            {("buyer_nip", "buyer.nip"), ("buyer_organization", "buyer.nip")},
            id="buyer-nip-checksum",
        ),
        pytest.param(
            {"<P_15>4010.00</P_15>": "<P_15>4011.50</P_15>"},
            {("totals", "total_gross")},
            id="gross-total-off-by-1.50",
        ),
        pytest.param(
            {"<P_15>4010.00</P_15>": "<P_15>4010.01</P_15>"},
            set(),
            id="gross-total-off-by-one-grosz-is-tolerated",
        ),
    ],
)
async def test_defective_xml_goes_to_review_with_the_right_findings(
    running: Stack, replacements: dict[str, str], expected_failed: set[tuple[str, str]]
) -> None:
    document_id = await running.accept("faktura.xml", _approvable_xml(**replacements))
    document = await running.wait(document_id)

    failed = await running.failed(document_id, Stage.VALIDATE)
    assert failed == expected_failed
    if expected_failed:
        assert document.status is DocumentStatus.NEEDS_REVIEW
        assert document.final is None
        states = {
            row.field: row.field_state
            for row in await running.findings(document_id, Stage.VALIDATE)
            if row.code == "field_state"
        }
        for _, field in expected_failed:
            assert states[field] is FieldState.RULE_FAILED
        assert document.last_error_code is None
    else:
        assert document.status is DocumentStatus.APPROVED


async def test_issue_date_after_the_intake_date_is_flagged(running: Stack) -> None:
    xml = _approvable_xml(**{"<P_1>2026-09-27</P_1>": "<P_1>2049-01-05</P_1>"})
    document_id = await running.accept("faktura.xml", xml)
    document = await running.wait(document_id)
    failed = await running.failed(document_id, Stage.VALIDATE)
    assert document.status is DocumentStatus.NEEDS_REVIEW
    assert ("issue_date", "issue_date") in failed


async def test_date_outside_the_schema_is_a_schema_invalid_review(running: Stack) -> None:
    xml = _approvable_xml(**{"<P_1>2026-09-27</P_1>": "<P_1>2099-01-05</P_1>"})
    document_id = await running.accept("faktura.xml", xml)
    document = await running.wait(document_id)
    assert document.status is DocumentStatus.NEEDS_REVIEW
    assert document.extracted is None
    assert {(r.stage, r.code) for r in await running.findings(document_id) if not r.passed} == {
        (Stage.EXTRACT, "ksef_schema_invalid")
    }


async def test_duplicate_invoice_in_another_file_is_flagged(running: Stack) -> None:
    first = await running.accept("a.xml", _approvable_xml())
    assert (await running.wait(first)).status is DocumentStatus.APPROVED
    # Same seller and number, different bytes (another buyer address line).
    changed = _approvable_xml(**{"plac Niepodległości 21": "plac Niepodległości 22"})
    assert changed != _approvable_xml()
    second = await running.accept("b.xml", changed)
    document = await running.wait(second)
    assert document.status is DocumentStatus.NEEDS_REVIEW
    rows = [r for r in await running.findings(second, Stage.VALIDATE) if r.code == "duplicate"]
    assert [(r.passed, r.field, r.kind) for r in rows] == [(False, "number", "already_received")]
    assert rows[0].params["document_ids"] == str(first)


@pytest.mark.parametrize(
    ("sample", "code", "kind"),
    [(2, "unsupported_variant", "correction"), (20, "unsupported_variant", "foreign_currency")],
)
async def test_unsupported_ksef_variant_is_a_review_not_a_failure(
    running: Stack, sample: int, code: str, kind: str
) -> None:
    path = Path(__file__).parents[1] / f"fixtures/ksef/official/FA_3_Przyklad_{sample}.xml"
    document_id = await running.accept(path.name, path.read_bytes())
    document = await running.wait(document_id)
    assert document.status is DocumentStatus.NEEDS_REVIEW
    assert document.extracted is None
    [finding] = [r for r in await running.findings(document_id, Stage.EXTRACT) if not r.passed]
    assert (finding.code, finding.kind) == (code, kind)
    assert [stage for stage, outcome, _ in await running.runs(document_id)] == [
        Stage.TEXT,
        Stage.CLASSIFY,
        Stage.EXTRACT,
    ]


async def test_official_sample_1_is_extracted_but_its_buyer_is_not_us(running: Stack) -> None:
    path = Path(__file__).parents[1] / "fixtures/ksef/official/FA_3_Przyklad_1.xml"
    document_id = await running.accept(path.name, path.read_bytes())
    document = await running.wait(document_id)
    assert document.status is DocumentStatus.NEEDS_REVIEW
    assert await running.failed(document_id, Stage.VALIDATE) == {
        ("buyer_organization", "buyer.nip")
    }


# ---------------------------------------------------------- the fake provider, end to end


async def test_pdf_outside_the_manifest_is_review_with_the_fake_code_not_failed(
    running: Stack,
) -> None:
    document_id = await running.accept("obca.pdf", _unknown_invoice_pdf())
    document = await running.wait(document_id)
    assert document.status is DocumentStatus.NEEDS_REVIEW
    assert document.doc_type is DocType.UNKNOWN
    assert document.content_kind is ContentKind.TEXT
    assert document.failed_stage is None
    assert document.last_error_code is None
    [finding] = [r for r in await running.findings(document_id) if not r.passed]
    assert finding.stage is Stage.CLASSIFY
    assert finding.code == "fake_provider_unknown_file"
    assert all(o is StageOutcome.OK for _, o, _ in await running.runs(document_id))


async def test_jpeg_outside_the_manifest_is_review_with_the_fake_code(running: Stack) -> None:
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.effect_noise((64, 64), 40).convert("RGB").save(buffer, format="JPEG")
    document_id = await running.accept("foto.jpg", buffer.getvalue())
    document = await running.wait(document_id)
    assert document.status is DocumentStatus.NEEDS_REVIEW
    assert document.content_kind is ContentKind.IMAGE
    codes = {r.code for r in await running.findings(document_id) if not r.passed}
    assert codes == {"fake_provider_unknown_file"}


async def test_pdf_naming_exactly_one_manifest_number_gets_that_answer(running: Stack) -> None:
    """The number in the text decides (PDF bytes differ between library versions)."""
    entry = next(e for e in _manifest() if e["path"] == "invoice/pdf/0001.pdf")
    number = entry["expected"]["number"]
    data = minimal_pdf([f"Faktura nr {number}", "inny uklad strony, inne bajty pliku", "x" * 40])
    assert hashlib.sha256(data).hexdigest() != entry["sha256"]
    document_id = await running.accept("przerobiona.pdf", data)
    document = await running.wait(document_id)
    assert document.doc_type is DocType.INVOICE
    assert document.extracted is not None and document.extracted["number"] == number
    # Only the number is in this PDF's text: the other values are uncertain.
    assert document.status is DocumentStatus.NEEDS_REVIEW


async def test_pdf_naming_two_manifest_numbers_is_ambiguous_and_unknown(running: Stack) -> None:
    numbers = [e["expected"]["number"] for e in _manifest()[:2]]
    data = minimal_pdf([f"Faktura nr {numbers[0]} oraz {numbers[1]}", "y" * 60])
    document_id = await running.accept("dwie.pdf", data)
    document = await running.wait(document_id)
    assert document.status is DocumentStatus.NEEDS_REVIEW
    assert document.doc_type is DocType.UNKNOWN
    assert {r.code for r in await running.findings(document_id) if not r.passed} == {
        "fake_provider_unknown_file"
    }


async def test_eml_unknown_to_the_fake_provider_goes_to_a_person(running: Stack) -> None:
    eml = (
        b"From: Jan Kowalski <jan@klient.example>\r\nTo: biuro@wektra.example\r\n"
        b"Subject: Pytanie o fakture\r\nDate: Mon, 23 Nov 2026 10:00:00 +0100\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n\r\nDzien dobry, prosze o duplikat.\r\n"
    )
    document_id = await running.accept("pytanie.eml", eml)
    document = await running.wait(document_id)
    assert document.content_kind is ContentKind.EMAIL
    assert document.doc_type is DocType.CUSTOMER_EMAIL
    assert document.department is Department.CUSTOMER_SERVICE
    assert document.status is DocumentStatus.NEEDS_REVIEW
    # Extracted since stage 6; the fake provider does not know this message.
    assert {r.code for r in await running.findings(document_id) if not r.passed} == {
        "fake_provider_unknown_file"
    }
    assert document.source_text is not None and "duplikat" in document.source_text


# ------------------------------------------------------------------------ corrupt files


@pytest.mark.parametrize(
    ("name", "data", "code"),
    [
        pytest.param("a.pdf", b"%PDF-1.4\n" + b"garbage garbage " * 20, "corrupt_file", id="pdf"),
        pytest.param("b.xml", b'<?xml version="1.0"?><Faktura><Fa>', "corrupt_file", id="xml"),
        pytest.param(
            "c.xml",
            b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><Faktura/>',
            "corrupt_file",
            id="xml-with-doctype",
        ),
        pytest.param(
            "d.xml",
            b'<?xml version="1.0"?><nie-faktura><a/></nie-faktura>',
            "unsupported_file_type",
            id="xml-other-root",
        ),
    ],
)
async def test_corrupt_files_fail_at_once_without_retries(
    running: Stack, amqp: AbstractRobustConnection, name: str, data: bytes, code: str
) -> None:
    document_id = await running.accept(name, data)
    document = await running.wait(document_id)
    assert document.status is DocumentStatus.FAILED
    assert document.failed_stage is Stage.TEXT
    assert document.last_error_code == code
    assert await running.runs(document_id) == [(Stage.TEXT, StageOutcome.FAILED, 1)]
    await running.wait(document_id)
    dead = await _wait_for_dead(amqp, 1)
    assert dead[0].headers["x-error-code"] == code
    assert json.loads(dead[0].body)["document_id"] == str(document_id)


async def _wait_for_dead(
    amqp: AbstractRobustConnection, count: int
) -> list[AbstractIncomingMessage]:
    deadline = asyncio.get_running_loop().time() + 15
    while await _queue_depth(amqp, DEAD_QUEUE) < count:
        assert asyncio.get_running_loop().time() < deadline, "no copy in q.dead"
        await asyncio.sleep(0.1)
    return await _take_all(amqp, DEAD_QUEUE)


async def test_a_missing_stored_file_is_retried_three_times_then_failed(
    stack: Stack, amqp: AbstractRobustConnection
) -> None:
    stack.expire_retries_at_once()
    await stack.start_workers()
    document_id = await stack.accept("x.xml", _approvable_xml())
    document = await stack.document(document_id)
    (stack.settings.data_dir / document.stored_path).unlink()
    await stack.start_relays(1)
    document = await stack.wait(document_id)
    assert document.status is DocumentStatus.FAILED
    assert document.failed_stage is Stage.TEXT
    assert document.last_error_code == "file_not_found"
    assert await stack.runs(document_id) == [
        (Stage.TEXT, StageOutcome.RETRY, 1),
        (Stage.TEXT, StageOutcome.RETRY, 2),
        (Stage.TEXT, StageOutcome.RETRY, 3),
        (Stage.TEXT, StageOutcome.FAILED, 4),
    ]
    dead = await _wait_for_dead(amqp, 1)
    assert dead[0].headers["x-error-code"] == "file_not_found"


# ----------------------------------------------------------------------------- duplicates


async def test_duplicate_upload_is_409_with_the_existing_id(running: Stack) -> None:
    data = _approvable_xml()
    first = await running.upload("one.xml", data)
    assert first.status_code == 202
    again = await running.upload("renamed.xml", data, "text/xml")
    assert again.status_code == 409
    assert again.json() == {"code": "duplicate_document", "id": first.json()["id"]}
    document = await running.wait(uuid.UUID(first.json()["id"]))
    assert document.status is DocumentStatus.APPROVED
    # A duplicate after processing is still the same document, and nothing new is queued.
    pending_before = len(await running.outbox())
    late = await running.upload("late.xml", data)
    assert (late.status_code, late.json()["id"]) == (409, first.json()["id"])
    assert len(await running.outbox()) == pending_before
    assert document.original_filename == "one.xml"


async def test_concurrent_identical_uploads_make_one_document(running: Stack) -> None:
    data = _approvable_xml("777/09/26")
    responses = await asyncio.gather(*(running.upload(f"c{i}.xml", data) for i in range(12)))
    codes = sorted(r.status_code for r in responses)
    assert codes == [202] + [409] * 11
    ids = {r.json()["id"] for r in responses}
    assert len(ids) == 1
    document = await running.wait(uuid.UUID(ids.pop()))
    assert document.status is DocumentStatus.APPROVED
    assert [o for _, o, _ in await running.runs(document.id)] == [StageOutcome.OK] * 4


async def test_duplicate_and_stale_stage_messages_do_not_change_state(running: Stack) -> None:
    document_id = await running.accept("s.xml", _approvable_xml())
    done = await running.wait(document_id)
    assert done.status is DocumentStatus.APPROVED

    stage_rows = [row for row in await running.outbox() if row.exchange == PIPELINE_EXCHANGE]
    # An approved invoice is also queued for `export` (stage 6), not consumed here.
    assert [row.payload["stage"] for row in stage_rows] == [
        *(s.value for s in PIPELINE_STAGES),
        Stage.EXPORT.value,
    ]
    findings_before = [
        (r.stage, r.code, r.field, r.passed) for r in await running.findings(document_id)
    ]
    runs_before = await running.runs(document_id)
    outbox_before = len(await running.outbox())

    # Replay the stages this test's worker consumes, plus messages with mismatched state.
    replayed = [row for row in stage_rows if row.payload["stage"] != Stage.EXPORT.value]
    async with running.factory() as session, session.begin():
        for row in replayed:
            await enqueue_stage(session, StageMessage.model_validate(row.payload))
        await enqueue_stage(
            session,
            StageMessage(
                document_id=document_id,
                stage=Stage.TEXT,
                version=done.version,  # right version, wrong status
                correlation_id=uuid.uuid4(),
            ),
        )
        await enqueue_stage(
            session,
            StageMessage(
                document_id=document_id,
                stage=Stage.VALIDATE,
                version=done.version + 7,  # a version from the future
                correlation_id=uuid.uuid4(),
            ),
        )
    sent = len(replayed) + 2

    async def settled() -> list[tuple[Stage, StageOutcome, int]]:
        deadline = asyncio.get_running_loop().time() + 20
        while True:
            runs = await running.runs(document_id)
            if len(runs) >= len(runs_before) + sent and not await running.outbox(
                unpublished_only=True
            ):
                return runs
            assert asyncio.get_running_loop().time() < deadline, runs
            await asyncio.sleep(0.1)

    runs_after = await settled()
    assert runs_after[: len(runs_before)] == runs_before
    assert [o for _, o, _ in runs_after[len(runs_before) :]] == [StageOutcome.SKIPPED] * sent
    after = await running.document(document_id)
    assert (after.status, after.version, after.extracted, after.final, after.last_error_code) == (
        done.status,
        done.version,
        done.extracted,
        done.final,
        done.last_error_code,
    )
    assert [(r.stage, r.code, r.field, r.passed) for r in await running.findings(document_id)] == (
        findings_before
    )
    # Only the injected messages were added to the outbox: no event, no next stage.
    assert len(await running.outbox()) == outbox_before + sent


async def test_the_same_stage_message_five_times_runs_each_stage_once(stack: Stack) -> None:
    """Concurrent deliveries of one message: one commit wins, the rest are discarded."""
    await stack.start_workers()
    document_id = await stack.accept("five.xml", _approvable_xml())
    [first] = [r for r in await stack.outbox() if r.exchange == PIPELINE_EXCHANGE]
    async with stack.factory() as session, session.begin():
        for _ in range(4):
            await enqueue_stage(session, StageMessage.model_validate(first.payload))
    await stack.start_relays(1)
    document = await stack.wait(document_id)
    assert document.status is DocumentStatus.APPROVED
    assert document.version == 5
    runs = await stack.runs(document_id)
    assert [stage for stage, outcome, _ in runs if outcome is StageOutcome.OK] == list(
        PIPELINE_STAGES
    )
    assert StageOutcome.FAILED not in {outcome for _, outcome, _ in runs}
    assert (
        len([r for r in await stack.findings(document_id, Stage.VALIDATE) if r.code == "totals"])
        == 1
    )


# ------------------------------------------------------------------- relay and the outbox


async def test_relay_killed_after_each_committed_success_loses_nothing(
    stack: Stack, amqp: AbstractRobustConnection
) -> None:
    await stack.start_workers()
    document_id = await stack.accept("k.xml", _approvable_xml())
    assert (await stack.document(document_id)).status is DocumentStatus.RECEIVED
    assert await _queue_depth(amqp, stage_queue(Stage.TEXT)) == 0  # relay never ran

    steps = [
        (DocumentStatus.TEXT_READY, Stage.CLASSIFY),
        (DocumentStatus.CLASSIFIED, Stage.EXTRACT),
        (DocumentStatus.EXTRACTED, Stage.VALIDATE),
        # An approved invoice is queued for `export` (stage 6); no export consumer here.
        (DocumentStatus.APPROVED, Stage.EXPORT),
    ]
    for status, next_stage in steps:
        await stack.relay_pass()  # a new relay process, killed right after its pass
        document = await stack.wait(document_id, lambda d, s=status: d.status is s)
        pending = await stack.outbox(unpublished_only=True)
        queued = [r for r in pending if r.exchange == PIPELINE_EXCHANGE]
        # The success is committed together with the message for the next stage...
        [message] = queued
        assert message.payload["stage"] == next_stage.value
        assert message.payload["version"] == document.version
        # ...and without a relay nothing moves on.
        await asyncio.sleep(0.4)
        assert (await stack.document(document_id)).status is status
    # Last pass: the remaining events go out; the outbox is empty afterwards.
    await stack.relay_pass()
    assert await stack.outbox(unpublished_only=True) == []
    assert [o for _, o, _ in await stack.runs(document_id)] == [StageOutcome.OK] * 4


async def test_relay_killed_after_a_committed_failure_loses_nothing(
    stack: Stack, amqp: AbstractRobustConnection
) -> None:
    await stack.start_workers()
    document_id = await stack.accept("bad.pdf", b"%PDF-1.4\nthis is not a pdf at all " * 8)
    await stack.relay_pass()  # publishes the first text message, then "dies"
    document = await stack.wait(document_id)
    assert document.status is DocumentStatus.FAILED

    pending = await stack.outbox(unpublished_only=True)
    dead_rows = [r for r in pending if r.exchange == "dead"]
    [dead_row] = dead_rows
    assert dead_row.headers == {"x-error-code": "corrupt_file"}
    assert dead_row.payload["document_id"] == str(document_id)
    assert any(r.exchange == "events" for r in pending)
    assert await _queue_depth(amqp, DEAD_QUEUE) == 0

    await stack.relay_pass()  # restarted relay
    assert await stack.outbox(unpublished_only=True) == []
    [copy] = await _wait_for_dead(amqp, 1)
    assert copy.headers["x-error-code"] == "corrupt_file"
    after = await stack.document(document_id)
    assert (after.status, after.version, after.failed_stage) == (
        DocumentStatus.FAILED,
        document.version,
        Stage.TEXT,
    )


async def test_relay_killed_after_a_committed_retry_loses_nothing(
    stack: Stack, amqp: AbstractRobustConnection
) -> None:
    await stack.start_workers()
    data = _approvable_xml()
    document_id = await stack.accept("r.xml", data)
    stored = stack.settings.data_dir / (await stack.document(document_id)).stored_path
    stored.unlink()  # the volume is "not mounted"
    await stack.relay_pass()
    document = await stack.wait(document_id, lambda d: d.last_error_code == "file_not_found")
    assert document.status is DocumentStatus.RECEIVED

    [pending] = [r for r in await stack.outbox(unpublished_only=True) if r.exchange == "retry.5s"]
    assert pending.payload["attempt"] == 2
    assert pending.payload["version"] == document.version
    assert await _queue_depth(amqp, retry_queue(5)) == 0

    await stack.relay_pass()  # restarted relay delivers the retry
    assert await _queue_depth(amqp, retry_queue(5)) == 1
    stored.write_bytes(data)  # the volume is back
    stack.expire_retries_at_once()
    await stack.start_relays(1)
    document = await stack.wait(document_id)
    assert document.status is DocumentStatus.APPROVED
    outcomes = [(s, o, a) for s, o, a in await stack.runs(document_id)]
    assert outcomes[0] == (Stage.TEXT, StageOutcome.RETRY, 1)
    assert outcomes[1] == (Stage.TEXT, StageOutcome.OK, 2)


class _Crash(BaseException):
    """Not an `Exception`: the relay's handler for failed publishes must not catch it."""


class _PublishThenCrash:
    """An exchange whose publish succeeds (confirmed), then the relay process "dies"."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    async def publish(self, *args: Any, **kwargs: Any) -> None:
        await self._inner.publish(*args, **kwargs)
        raise _Crash


async def test_relay_killed_between_publish_and_commit_redelivers_harmlessly(stack: Stack) -> None:
    await stack.start_workers()
    document_id = await stack.accept("d.xml", _approvable_xml())

    broker = BrokerConnection(stack.settings.rabbitmq_url, reconnect_interval=0.2)
    broker.start()
    try:
        await broker.wait_connected(10)
        relay = OutboxRelay(stack.factory, broker)
        exchanges = await relay._ensure_exchanges()

        relay._exchanges = {
            name: cast(Any, _PublishThenCrash(ex)) for name, ex in exchanges.items()
        }
        with pytest.raises(_Crash):
            await relay.run_once()
    finally:
        await broker.close()

    # The row stayed unpublished (rolled back) although the broker has the message.
    assert len(await stack.outbox(unpublished_only=True)) == 2  # first stage message + event
    await stack.wait(document_id, lambda d: d.status is DocumentStatus.TEXT_READY)

    await stack.start_relays(1)  # the restarted relay publishes the same rows again
    document = await stack.wait(document_id)
    assert document.status is DocumentStatus.APPROVED
    assert document.version == 5
    runs = await stack.runs(document_id)
    assert [(s, o) for s, o, _ in runs if o is StageOutcome.OK] == [
        (s, StageOutcome.OK) for s in PIPELINE_STAGES
    ]
    skipped = [s for s, o, _ in runs if o is StageOutcome.SKIPPED]
    assert skipped == [Stage.TEXT]  # the duplicate delivery
    await stack.wait_outbox_drained(10)


async def test_two_relays_and_the_pipeline_process_each_message_once(stack: Stack) -> None:
    await stack.start_workers()
    ids = [
        await stack.accept(f"m{i}.xml", _approvable_xml(f"{300 + i:03d}/10/26")) for i in range(10)
    ]
    await stack.start_relays(2, batch_size=3)
    documents = [await stack.wait(i) for i in ids]
    assert {d.status for d in documents} == {DocumentStatus.APPROVED}
    for document in documents:
        runs = await stack.runs(document.id)
        # A double publish would show up as a skipped (duplicate) run.
        assert [(s, o) for s, o, _ in runs] == [(s, StageOutcome.OK) for s in PIPELINE_STAGES]
        assert document.version == 5
    await stack.wait_outbox_drained()  # the final events commit with the last status
    await stack.stop_relays()
    rows = await stack.outbox()
    assert all(r.published_at is not None and r.attempts == 0 for r in rows)
    assert sum(relay.published_total for relay in stack.relays) == len(rows)


# ------------------------------------------------------------------------ reclassification


async def test_reclassification_clears_later_findings_and_data(running: Stack) -> None:
    # A PDF naming a manifest number but printing nothing else: the fake model extracts
    # the record, whose values are not in the text, so it waits in NEEDS_REVIEW (the
    # committed example PDF itself is approved since grounding).
    entry = next(e for e in _manifest() if e["path"] == "invoice/pdf/0000.pdf")
    number = entry["expected"]["number"]
    data = minimal_pdf([f"Faktura nr {number}", "tekst bez pozostalych danych", "x" * 40])
    document_id = await running.accept("p.pdf", data)
    document = await running.wait(document_id)
    assert document.status is DocumentStatus.NEEDS_REVIEW
    assert document.extracted is not None
    before = {r.stage for r in await running.findings(document_id)}
    assert Stage.VALIDATE in before
    # A hand-edited approval must not survive either.
    async with running.factory() as session, session.begin():
        await session.execute(
            text("UPDATE documents SET final = extracted WHERE id = :id"), {"id": document_id}
        )
        for stage in (Stage.CLASSIFY, Stage.EXTRACT):  # make sure every stage had a finding
            session.add(
                ValidationResult(
                    document_id=document_id, stage=stage, code="old_note", passed=False, params={}
                )
            )

    async with running.factory() as session, session.begin():
        resumed = await reclassify_document(
            session, document_id, DocType.TRAINEE_REQUEST, Department.TRAINEE_OFFICE
        )
    assert resumed.stage is Stage.EXTRACT

    # The workers are running: look at what the second pass left (old findings are gone).
    document = await running.wait(
        document_id,
        lambda d: d.status is DocumentStatus.NEEDS_REVIEW and d.version > resumed.version,
    )
    assert document.doc_type is DocType.TRAINEE_REQUEST
    assert document.department is Department.TRAINEE_OFFICE
    assert document.extracted is None
    assert document.final is None
    rows = await running.findings(document_id)
    # Trainee requests are extracted since stage 6: the fake provider knows this file as an
    # invoice and has no trainee request answer for it.
    assert [(r.stage, r.code, r.passed) for r in rows] == [
        (Stage.EXTRACT, "fake_provider_unknown_file", False)
    ]


async def test_reclassification_state_right_after_the_action(stack: Stack) -> None:
    """No workers: the state the action leaves behind is exactly specified."""
    await stack.start_workers()
    await stack.start_relays(1)
    document_id = await stack.accept("u.pdf", _unknown_invoice_pdf())
    document = await stack.wait(document_id)
    assert document.status is DocumentStatus.NEEDS_REVIEW
    assert {r.stage for r in await stack.findings(document_id)} == {Stage.CLASSIFY}
    await stack.stop_relays()  # the action's messages stay in the outbox

    async with stack.factory() as session, session.begin():
        resumed = await reclassify_document(
            session, document_id, DocType.INVOICE, Department.ACCOUNTING
        )
    after = await stack.document(document_id)
    assert after.status is DocumentStatus.CLASSIFIED
    assert (after.doc_type, after.department) == (DocType.INVOICE, Department.ACCOUNTING)
    assert (after.extracted, after.final) == (None, None)
    assert after.version == document.version + 1 == resumed.version
    assert await stack.findings(document_id) == []
    [message] = [
        r for r in await stack.outbox(unpublished_only=True) if r.exchange == PIPELINE_EXCHANGE
    ]
    assert message.payload["stage"] == "extract"
    assert message.payload["version"] == after.version

    # And the document keeps going: the fake provider still does not know the file.
    await stack.start_relays(1)
    final = await stack.wait(
        document_id, lambda d: d.status is DocumentStatus.NEEDS_REVIEW and d.version > after.version
    )
    assert final.doc_type is DocType.INVOICE
    assert {(r.stage, r.code) for r in await stack.findings(document_id) if not r.passed} == {
        (Stage.EXTRACT, "fake_provider_unknown_file")
    }


# ------------------------------------------------------------------- found bugs (fixed)


# Was a strict xfail: the text stage scanned the first kilobyte for `%PDF-` before XML and
# e-mail; it now follows the content type intake stored.
@pytest.mark.parametrize("kind", ["xml", "eml"])
async def test_xml_or_email_mentioning_a_pdf_header_is_not_read_as_pdf(
    running: Stack, kind: str
) -> None:
    if kind == "xml":
        xml = _approvable_xml().decode("utf-8")
        data = xml.replace("<Podmiot1>", "<!-- skan %PDF-1.4 -->\n<Podmiot1>", 1).encode("utf-8")
        name = "faktura.xml"
    else:
        data = b"From: a@b.example\r\nSubject: zalacznik\r\n\r\nW zalaczeniu %PDF-1.4 ... tekst\r\n"
        name = "mail.eml"
    document_id = await running.accept(name, data)
    document = await running.wait(document_id)
    assert document.status is not DocumentStatus.FAILED, document.last_error_code
