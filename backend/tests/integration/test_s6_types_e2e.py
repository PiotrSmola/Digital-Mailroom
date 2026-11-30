"""Stage 6, end to end: the seed loads the trainees and uploads the committed examples
through intake; the outbox relay, the broker and the workers (real handlers, provider
`fake`) take the trainee requests and customer e-mails to their final status.

Clean records end APPROVED and defective ones NEEDS_REVIEW with the rule codes of their
defects. The scanned trainee request has no source text before OCR (stage 3), so only
the rules can confirm its fields; it is defective anyway.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import aio_pika
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digital_mailroom.config import Settings
from digital_mailroom.db.models import Department, Document, ValidationResult
from digital_mailroom.db.session import create_engine, create_session_factory, session_scope
from digital_mailroom.db.trainees import Trainee
from digital_mailroom.domain.document import DocType, FieldState
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.messaging.connection import BrokerConnection
from digital_mailroom.messaging.relay import OutboxRelay
from digital_mailroom.messaging.topology import (
    DEAD_QUEUE,
    RETRY_DELAYS_SECONDS,
    declare_topology,
    retry_queue,
    stage_queue,
)
from digital_mailroom.pipeline.runner import StageRunner
from digital_mailroom.pipeline.stages import build_handlers
from digital_mailroom.pipeline.worker import StageConsumer
from digital_mailroom.tools.seed import seed_examples, seed_trainees
from digital_mailroom.tools.synth.manifest import MANIFEST_NAME, ManifestEntry, read_manifest
from digital_mailroom.tools.synth.trainees import ROSTER_ROWS

EXAMPLES_DIR = Path("/datasets/examples")
pytestmark = pytest.mark.skipif(
    not (EXAMPLES_DIR / MANIFEST_NAME).is_file(), reason="datasets/examples is not mounted"
)

Factory = async_sessionmaker[AsyncSession]
STAGES = (Stage.TEXT, Stage.CLASSIFY, Stage.EXTRACT, Stage.VALIDATE)
TERMINAL = frozenset({DocumentStatus.APPROVED, DocumentStatus.NEEDS_REVIEW, DocumentStatus.FAILED})
DEFECT_FINDINGS: dict[str, set[tuple[str, str, str]]] = {
    "trainee_number_format": {
        ("trainee_number_format", "invalid_format", "trainee_number"),
        ("trainee_registry", "unknown_trainee", "trainee_number"),
    },
    "unknown_trainee": {("trainee_registry", "unknown_trainee", "trainee_number")},
    "unknown_course": {("trainee_registry", "unknown_course", "course_code")},
    "trainee_course_mismatch": {("trainee_registry", "not_enrolled", "course_code")},
    "invalid_sender_address": {("sender_address", "invalid_address", "sender")},
}
DEPARTMENT = {
    DocType.TRAINEE_REQUEST: Department.TRAINEE_OFFICE,
    DocType.CUSTOMER_EMAIL: Department.CUSTOMER_SERVICE,
}


def new_type_entries() -> list[ManifestEntry]:
    if not (EXAMPLES_DIR / MANIFEST_NAME).is_file():
        return []
    return [
        e
        for e in read_manifest(EXAMPLES_DIR / MANIFEST_NAME)
        if e.doc_type.value in ("trainee_request", "customer_email")
    ]


async def _purge_queues(settings: Settings) -> None:
    connection = await aio_pika.connect_robust(settings.rabbitmq_url, timeout=10)
    try:
        channel = await connection.channel()
        topology = await declare_topology(channel)
        names = [stage_queue(stage) for stage in Stage]
        names += [retry_queue(delay) for delay in RETRY_DELAYS_SECONDS] + [DEAD_QUEUE]
        for name in names:
            await topology.queues[name].purge()
        await channel.close()
    finally:
        await connection.close()


@pytest.fixture
async def processed(
    migrated_database: Settings, tmp_path: Path
) -> AsyncIterator[tuple[Factory, dict[str, Document]]]:
    """Seed trainees and examples, run the pipeline until every document is final."""
    settings = migrated_database.model_copy(
        update={"data_dir": tmp_path, "examples_dir": EXAMPLES_DIR, "llm_provider": "fake"}
    )
    await _purge_queues(settings)
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    broker = BrokerConnection(settings.rabbitmq_url, reconnect_interval=0.2)
    broker.start()
    runner = StageRunner(
        settings=settings,
        session_factory=factory,
        handlers=build_handlers(settings),
        requeue_delay=0.1,
    )
    consumer = StageConsumer(broker, runner, STAGES, concurrency=4)
    stop = asyncio.Event()
    relay = OutboxRelay(factory, broker, batch_size=100, idle_interval=0.05, max_idle_interval=0.2)
    relay_task: asyncio.Task[None] | None = None
    try:
        async with session_scope(factory) as session:
            await seed_trainees(session)
        summary = await seed_examples(
            factory, examples_dir=EXAMPLES_DIR, data_dir=tmp_path, max_bytes=10 * 1024 * 1024
        )
        assert summary.failed == 0
        await asyncio.wait_for(consumer.start(), timeout=10)
        relay_task = asyncio.create_task(relay.run(stop))
        names = {"-".join(Path(entry.path).parts): entry.path for entry in new_type_entries()}
        deadline = asyncio.get_running_loop().time() + 90
        while True:
            async with factory() as session:
                rows = list(
                    await session.scalars(
                        select(Document).where(Document.original_filename.in_(names))
                    )
                )
            if len(rows) == len(names) and all(row.status in TERMINAL for row in rows):
                break
            assert asyncio.get_running_loop().time() < deadline, [
                (row.original_filename, row.status, row.last_error_code) for row in rows
            ]
            await asyncio.sleep(0.1)
        yield factory, {names[row.original_filename]: row for row in rows}
    finally:
        stop.set()
        if relay_task is not None:
            await asyncio.wait_for(relay_task, timeout=15)
        await asyncio.wait_for(consumer.stop(), timeout=15)
        await broker.close()
        await engine.dispose()


async def _findings(factory: Factory, document_id: uuid.UUID) -> list[ValidationResult]:
    async with factory() as session:
        statement = (
            select(ValidationResult)
            .where(
                ValidationResult.document_id == document_id,
                ValidationResult.stage == Stage.VALIDATE,
            )
            .order_by(ValidationResult.id)
        )
        return list(await session.scalars(statement))


async def test_new_examples_end_to_end(processed: tuple[Factory, dict[str, Document]]) -> None:
    factory, documents = processed
    report: dict[str, tuple[str, list[tuple[str, str | None, str | None]]]] = {}
    for entry in new_type_entries():
        document = documents[entry.path]
        doc_type = DocType(entry.doc_type.value)
        assert document.doc_type is doc_type, entry.path
        assert document.department is DEPARTMENT[doc_type]
        assert document.last_error_code is None
        expected = {k: v for k, v in entry.expected.items() if k != "defects"}
        assert document.extracted == expected, entry.path
        rows = await _findings(factory, document.id)
        failed_rules = {
            (row.code, row.kind or "", row.field or "")
            for row in rows
            if not row.passed and row.code != "field_state"
        }
        report[entry.path] = (
            document.status.value,
            sorted((r.code, r.kind, r.field) for r in rows if not r.passed),
        )
        if entry.defects:
            wanted = set().union(*(DEFECT_FINDINGS[d] for d in entry.defects))
            assert document.status is DocumentStatus.NEEDS_REVIEW, entry.path
            assert failed_rules == wanted, entry.path
            states = {row.field: row.field_state for row in rows if row.code == "field_state"}
            assert all(states[field] is FieldState.RULE_FAILED for _, _, field in wanted)
            assert document.final is None
        else:
            assert document.status is DocumentStatus.APPROVED, (entry.path, report[entry.path])
            assert all(row.passed for row in rows)
            assert document.final == document.extracted
    print("\n".join(f"{path}: {status} {failed}" for path, (status, failed) in report.items()))


async def test_trainees_seed_is_idempotent(migrated_database: Settings) -> None:
    engine = create_engine(migrated_database)
    factory = create_session_factory(engine)
    try:
        async with session_scope(factory) as session:
            first = await seed_trainees(session)
        async with session_scope(factory) as session:
            row = await session.scalar(select(Trainee).limit(1))
            assert row is not None
            row.full_name = "Someone Else"
        async with session_scope(factory) as session:
            second = await seed_trainees(session)
        async with factory() as session:
            count = await session.scalar(select(func.count()).select_from(Trainee))
    finally:
        await engine.dispose()
    assert (first.created, first.updated, first.unchanged) == (len(ROSTER_ROWS), 0, 0)
    assert (second.created, second.updated, second.unchanged) == (0, 1, len(ROSTER_ROWS) - 1)
    assert count == len(ROSTER_ROWS)
