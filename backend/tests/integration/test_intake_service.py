"""Intake service against a real (scratch) PostgreSQL database."""

import asyncio
import os
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digital_mailroom.config import Settings
from digital_mailroom.db.models import Document, OutboxMessage
from digital_mailroom.db.session import create_engine, create_session_factory
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.intake import (
    EmptyFileError,
    FileTooLargeError,
    IngestResult,
    UnsupportedFileTypeError,
    ingest,
)
from digital_mailroom.intake import service as intake_service
from digital_mailroom.messaging.messages import DocumentEvent, DocumentEventType, StageMessage
from digital_mailroom.messaging.topology import EVENTS_EXCHANGE, PIPELINE_EXCHANGE

# 23:30 UTC on 31 March is already 1 April in Warsaw (CEST, UTC+2).
NOW = datetime(2026, 3, 31, 23, 30, tzinfo=UTC)
MAIL = b"From: Jan <jan@example.com>\r\nSubject: Wniosek\r\n\r\nDzien dobry\r\n"


def pdf_bytes() -> bytes:
    return b"%PDF-1.4\n%" + os.urandom(64).hex().encode() + b"\n%%EOF\n"


@pytest.fixture
async def factory(migrated_database: Settings) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_engine(migrated_database)
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


async def _ingest(
    factory: async_sessionmaker[AsyncSession],
    data_dir: Path,
    content: bytes | AsyncIterator[bytes],
    *,
    filename: str | None = "faktura.pdf",
    content_type: str | None = "application/pdf",
    max_bytes: int = 1024 * 1024,
) -> IngestResult:
    async with factory() as session:
        return await ingest(
            session,
            data_dir=data_dir,
            filename=filename,
            content=content,
            content_type=content_type,
            now=NOW,
            max_bytes=max_bytes,
        )


async def _counts(factory: async_sessionmaker[AsyncSession]) -> tuple[int, int]:
    async with factory() as session:
        documents = await session.scalar(select(func.count()).select_from(Document))
        outbox = await session.scalar(select(func.count()).select_from(OutboxMessage))
    return documents or 0, outbox or 0


def _files(data_dir: Path) -> list[Path]:
    """Every file under DATA_DIR (temporary upload files included)."""
    return sorted(path for path in data_dir.rglob("*") if path.is_file())


@pytest.mark.parametrize(
    ("content", "filename", "extension", "content_type"),
    [
        (pdf_bytes(), "Faktura 07.pdf", ".pdf", "application/pdf"),
        (b"\xff\xd8\xff\xe0" + os.urandom(64), "scan.JPEG", ".jpg", "image/jpeg"),
        (b"\x89PNG\r\n\x1a\n" + os.urandom(64), "scan.png", ".png", "image/png"),
        (b'<?xml version="1.0" encoding="UTF-8"?><Faktura/>', "fa.xml", ".xml", "application/xml"),
        (MAIL, "wniosek.eml", ".eml", "message/rfc822"),
    ],
)
async def test_accepted_file_is_stored_and_queued_in_one_transaction(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    content: bytes,
    filename: str,
    extension: str,
    content_type: str,
) -> None:
    result = await _ingest(factory, tmp_path, content, filename=filename, content_type=None)

    assert not result.duplicate
    assert result.status is DocumentStatus.RECEIVED
    sha = result.sha256
    assert result.stored_path == f"documents/{sha[:2]}/{sha}{extension}"
    assert _files(tmp_path) == [tmp_path / "documents" / sha[:2] / f"{sha}{extension}"]
    assert (tmp_path / result.stored_path).read_bytes() == content

    async with factory() as session:
        document = await session.get_one(Document, result.document_id)
        outbox = (await session.scalars(select(OutboxMessage).order_by(OutboxMessage.id))).all()
    assert document.status is DocumentStatus.RECEIVED
    assert document.sha256 == sha
    assert document.stored_path == result.stored_path
    assert document.original_filename == filename
    assert document.content_type == content_type
    assert document.size_bytes == len(content)
    assert document.reference_date == date(2026, 4, 1)
    assert document.version == 1

    assert [(row.exchange, row.routing_key, row.published_at) for row in outbox] == [
        (PIPELINE_EXCHANGE, "stage.text", None),
        (EVENTS_EXCHANGE, "document.created", None),
    ]
    message = StageMessage.model_validate(outbox[0].payload)
    assert (message.document_id, message.stage, message.attempt, message.version) == (
        result.document_id,
        Stage.TEXT,
        1,
        document.version,
    )
    event = DocumentEvent.model_validate(outbox[1].payload)
    assert event.type is DocumentEventType.CREATED
    assert (event.document_id, event.status, event.department) == (
        result.document_id,
        DocumentStatus.RECEIVED,
        None,
    )
    assert event.at == NOW


async def test_streamed_content_is_stored_like_bytes(
    factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    content = pdf_bytes() * 5000  # several chunks

    async def stream() -> AsyncIterator[bytes]:
        for start in range(0, len(content), 1000):
            yield content[start : start + 1000]

    result = await _ingest(factory, tmp_path, stream())

    assert (tmp_path / result.stored_path).read_bytes() == content


async def test_same_bytes_again_return_the_existing_document_and_write_nothing(
    factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    content = pdf_bytes()
    first = await _ingest(factory, tmp_path, content)
    stored = tmp_path / first.stored_path
    written_at = stored.stat().st_mtime_ns

    second = await _ingest(factory, tmp_path, content, filename="other name.pdf")

    assert second.duplicate
    assert second.document_id == first.document_id
    assert second.stored_path == first.stored_path
    assert await _counts(factory) == (1, 2)
    assert _files(tmp_path) == [stored]
    assert stored.stat().st_mtime_ns == written_at


async def test_concurrent_uploads_of_the_same_bytes_create_one_document(
    factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    content = pdf_bytes()

    results = await asyncio.gather(*(_ingest(factory, tmp_path, content) for _ in range(5)))

    created = [result for result in results if not result.duplicate]
    assert len(created) == 1
    assert {result.document_id for result in results} == {created[0].document_id}
    assert await _counts(factory) == (1, 2)
    assert _files(tmp_path) == [tmp_path / created[0].stored_path]


async def test_too_large_upload_is_refused_while_streaming(
    factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    consumed = 0

    async def endless() -> AsyncIterator[bytes]:
        nonlocal consumed
        yield b"%PDF-1.4\n"
        while True:
            consumed += 1
            yield b"x" * 1000

    with pytest.raises(FileTooLargeError):
        await _ingest(factory, tmp_path, endless(), max_bytes=10_000)

    assert consumed <= 11  # stopped at the limit, not at the end of the stream
    assert await _counts(factory) == (0, 0)
    assert _files(tmp_path) == []


async def test_upload_of_exactly_the_limit_is_accepted(
    factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    content = b"%PDF-1.4\n" + b"x" * 91

    result = await _ingest(factory, tmp_path, content, max_bytes=100)

    assert not result.duplicate
    with pytest.raises(FileTooLargeError):
        await _ingest(factory, tmp_path, content + b"y", max_bytes=100)


@pytest.mark.parametrize(
    ("content", "error"),
    [
        (b"MZ\x90\x00" + os.urandom(64), UnsupportedFileTypeError),
        (b"", EmptyFileError),
    ],
)
async def test_refused_content_leaves_no_rows_and_no_files(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    content: bytes,
    error: type[Exception],
) -> None:
    with pytest.raises(error):
        await _ingest(factory, tmp_path, content)

    assert await _counts(factory) == (0, 0)
    assert _files(tmp_path) == []


async def test_failure_in_the_transaction_leaves_no_rows_and_no_files(
    factory: async_sessionmaker[AsyncSession], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken_event(*args: object, **kwargs: object) -> None:
        raise RuntimeError("outbox unavailable")

    monkeypatch.setattr(intake_service, "enqueue_event", broken_event)

    with pytest.raises(RuntimeError, match="outbox unavailable"):
        await _ingest(factory, tmp_path, pdf_bytes())

    assert await _counts(factory) == (0, 0)
    assert _files(tmp_path) == []


async def test_failure_after_placing_the_file_removes_it(
    factory: async_sessionmaker[AsyncSession], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_place = intake_service._place_file

    def place_then_fail(source: Path, target: Path) -> None:
        real_place(source, target)
        assert target.is_file()
        raise OSError("disk went away")

    monkeypatch.setattr(intake_service, "_place_file", place_then_fail)

    with pytest.raises(OSError, match="disk went away"):
        await _ingest(factory, tmp_path, pdf_bytes())

    assert await _counts(factory) == (0, 0)
    assert _files(tmp_path) == []


async def test_error_raised_by_the_stream_propagates_and_cleans_up(
    factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    class ClientGone(Exception):
        pass

    async def broken() -> AsyncIterator[bytes]:
        yield b"%PDF-1.4\n"
        raise ClientGone

    with pytest.raises(ClientGone):
        await _ingest(factory, tmp_path, broken())

    assert await _counts(factory) == (0, 0)
    assert _files(tmp_path) == []


async def test_naive_now_and_an_open_transaction_are_refused(
    factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    async with factory() as session:
        with pytest.raises(ValueError, match="time-zone aware"):
            await ingest(
                session,
                data_dir=tmp_path,
                filename="a.pdf",
                content=pdf_bytes(),
                content_type=None,
                now=datetime(2026, 1, 1),
            )
        await session.execute(select(1))
        with pytest.raises(RuntimeError, match="without a transaction"):
            await ingest(
                session,
                data_dir=tmp_path,
                filename="a.pdf",
                content=pdf_bytes(),
                content_type=None,
                now=NOW,
            )
    assert _files(tmp_path) == []
