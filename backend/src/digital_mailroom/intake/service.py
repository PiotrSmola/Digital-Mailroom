"""Document intake: store a received file and start the pipeline for it.

`ingest` is the one way a document enters the system (the upload endpoint and the seed
both call it). See `pipeline/README.md`, section "Intake".

1. The content is streamed into a temporary file under `DATA_DIR/documents/.incoming/`
   while its SHA-256 and size are computed; it is refused as soon as it exceeds the
   limit, so a huge upload is never held in memory or written out in full.
2. The type is decided from the first bytes (`filetypes.detect_file_type`).
3. In one transaction: `INSERT ... ON CONFLICT (sha256) DO NOTHING` the document
   (RECEIVED), the first `StageMessage(text, attempt=1)` and a `document.created` event
   in the outbox, and the temporary file is moved (`os.replace`) to its content-addressed
   place `documents/<sha[:2]>/<sha><ext>` before the commit.

Duplicates, including concurrent uploads of the same bytes: the unique index on
`sha256` makes a second insert wait for the first transaction. If that one commits, the
second insert does nothing and the existing id is returned (`duplicate=True`); if it
rolls back (after removing the file it placed), the second one proceeds. The stored file
is therefore written once, by the transaction that owns the row.

A failure before the commit leaves neither rows nor a new file behind. A failed COMMIT
is ambiguous (it may have been applied before the connection broke), so the file is
kept then: an unreferenced file is harmless (the next upload of the same bytes reuses
it), a document without its file is not.
"""

import asyncio
import contextlib
import dataclasses
import hashlib
import os
import tempfile
import uuid
from collections.abc import AsyncIterable
from datetime import date, datetime
from pathlib import Path
from typing import BinaryIO, ClassVar, Final

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from digital_mailroom.config import DEFAULT_MAX_UPLOAD_BYTES
from digital_mailroom.db.models import Document
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.intake.filetypes import (
    SNIFF_BYTES,
    FileType,
    detect_file_type,
    display_filename,
)
from digital_mailroom.log import get_logger
from digital_mailroom.messaging.events import document_created
from digital_mailroom.messaging.messages import StageMessage
from digital_mailroom.messaging.outbox import enqueue_event, enqueue_stage
from digital_mailroom.pipeline.contracts import (
    DOCUMENTS_DIR,
    intake_reference_date,
    resolve_stored_path,
    stored_path_for,
)

logger = get_logger(__name__)

# Temporary files of uploads in progress, inside DATA_DIR so the final move is a rename.
INCOMING_DIR: Final = f"{DOCUMENTS_DIR}/.incoming"
# `documents.version` of a new document (the first stage message carries it too).
INITIAL_VERSION: Final = 1
# Size of the slices `bytes` content is written in.
CHUNK_SIZE: Final = 256 * 1024


# --------------------------------------------------------------------------- errors


class IntakeError(Exception):
    """The upload is refused; `code` is the stable code the API returns."""

    code: ClassVar[str] = "intake_error"


class FileTooLargeError(IntakeError):
    code = "file_too_large"


class UnsupportedFileTypeError(IntakeError):
    code = "unsupported_file_type"


class EmptyFileError(IntakeError):
    code = "empty_file"


# --------------------------------------------------------------------------- result


@dataclasses.dataclass(frozen=True, slots=True)
class IngestResult:
    document_id: uuid.UUID
    status: DocumentStatus
    # True: these bytes were already received; `document_id` is the existing document.
    duplicate: bool
    sha256: str
    stored_path: str


# ------------------------------------------------------------------ receiving bytes


@dataclasses.dataclass(slots=True)
class _Received:
    path: Path
    sha256: str
    size: int
    head: bytes


async def _chunks(content: bytes | AsyncIterable[bytes]) -> AsyncIterable[bytes]:
    if isinstance(content, bytes | bytearray | memoryview):
        view = memoryview(content)
        for start in range(0, len(view), CHUNK_SIZE):
            yield bytes(view[start : start + CHUNK_SIZE])
        return
    async for chunk in content:
        if chunk:
            yield bytes(chunk)


def _open_temp(directory: Path) -> tuple[BinaryIO, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=directory, prefix="upload-", suffix=".part")
    return os.fdopen(fd, "wb"), Path(name)


def _finish_temp(handle: BinaryIO) -> None:
    handle.flush()
    os.fsync(handle.fileno())
    handle.close()


async def _receive(
    content: bytes | AsyncIterable[bytes], data_dir: Path, max_bytes: int
) -> _Received:
    """Stream `content` to a temporary file; hash, count and keep its first bytes."""
    handle, path = await asyncio.to_thread(_open_temp, data_dir.joinpath(*INCOMING_DIR.split("/")))
    digest = hashlib.sha256()
    size = 0
    head = bytearray()
    try:
        async for chunk in _chunks(content):
            size += len(chunk)
            if size > max_bytes:
                raise FileTooLargeError(f"upload exceeds {max_bytes} bytes")
            digest.update(chunk)
            if len(head) < SNIFF_BYTES:
                head += chunk[: SNIFF_BYTES - len(head)]
            await asyncio.to_thread(handle.write, chunk)
        await asyncio.to_thread(_finish_temp, handle)
    except BaseException:
        handle.close()
        path.unlink(missing_ok=True)
        raise
    return _Received(path=path, sha256=digest.hexdigest(), size=size, head=bytes(head))


def _place_file(source: Path, target: Path) -> None:
    """Move `source` to `target` unless it is already there.

    An existing target has the same digest, hence the same bytes (a leftover of an
    ambiguous commit failure), so it is kept as it is.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        os.replace(source, target)


# ------------------------------------------------------------------------- ingest


async def ingest(
    session: AsyncSession,
    *,
    data_dir: Path,
    filename: str | None,
    content: bytes | AsyncIterable[bytes],
    content_type: str | None,
    now: datetime,
    max_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
    uploaded_by: uuid.UUID | None = None,
) -> IngestResult:
    """Receive one file and start the pipeline for it (see the module docstring).

    `filename` and `content_type` are what the client sent: the name is stored for
    display only (sanitised, never used as a path), the declared type only helps where
    the content is ambiguous. `now` (time-zone aware) sets `reference_date` and the
    event time. `uploaded_by` is the signed-in user of an API upload (None for the
    seed); it is stored on the new document and in its `document.created` event (a
    duplicate keeps the original uploader).

    Owns the transaction: `session` must have none in progress; `ingest` commits on
    success and rolls back otherwise. Raises an `IntakeError` subclass for a refused
    upload; any exception raised by `content` itself propagates unchanged.
    """
    if session.in_transaction():
        raise RuntimeError("ingest needs a session without a transaction in progress")
    reference_date = intake_reference_date(now)  # also rejects a naive `now`

    received = await _receive(content, data_dir, max_bytes)
    try:
        if received.size == 0:
            raise EmptyFileError("the upload is empty")
        file_type = detect_file_type(received.head, filename=filename, content_type=content_type)
        if file_type is None:
            raise UnsupportedFileTypeError("not a PDF, JPEG, PNG, XML or e-mail message")
        return await _store(
            session,
            received=received,
            file_type=file_type,
            data_dir=data_dir,
            original_filename=display_filename(filename, file_type),
            reference_date=reference_date,
            now=now,
            uploaded_by=uploaded_by,
        )
    finally:
        with contextlib.suppress(OSError):
            await asyncio.to_thread(received.path.unlink, missing_ok=True)


async def _store(
    session: AsyncSession,
    *,
    received: _Received,
    file_type: FileType,
    data_dir: Path,
    original_filename: str,
    reference_date: date,
    now: datetime,
    uploaded_by: uuid.UUID | None,
) -> IngestResult:
    stored_path = stored_path_for(received.sha256, file_type.extension)
    target = resolve_stored_path(data_dir, stored_path)

    # Whether the target existed before this call; None until the move is attempted.
    target_existed: bool | None = None
    try:
        document_id = await session.scalar(
            insert(Document)
            .values(
                sha256=received.sha256,
                original_filename=original_filename,
                stored_path=stored_path,
                content_type=file_type.content_type,
                size_bytes=received.size,
                status=DocumentStatus.RECEIVED,
                reference_date=reference_date,
                version=INITIAL_VERSION,
                uploaded_by=uploaded_by,
            )
            .on_conflict_do_nothing(index_elements=[Document.sha256])
            .returning(Document.id)
        )
        if document_id is None:
            existing = (
                await session.execute(
                    select(Document.id, Document.status, Document.stored_path).where(
                        Document.sha256 == received.sha256
                    )
                )
            ).one()
            await session.rollback()
            logger.info("document_duplicate", document_id=str(existing.id), sha256=received.sha256)
            return IngestResult(
                document_id=existing.id,
                status=existing.status,
                duplicate=True,
                sha256=received.sha256,
                stored_path=existing.stored_path,
            )

        correlation_id = uuid.uuid4()
        await enqueue_stage(
            session,
            StageMessage(
                document_id=document_id,
                stage=Stage.TEXT,
                attempt=1,
                version=INITIAL_VERSION,
                correlation_id=correlation_id,
            ),
        )
        await enqueue_event(
            session,
            document_created(document_id, version=INITIAL_VERSION, uploaded_by=uploaded_by, at=now),
        )
        # Last step before the commit, while this transaction holds the row: no other
        # intake of these bytes can get past its INSERT until we commit or roll back, so
        # a target that appears now was placed by us (even if we were cancelled while
        # the move ran in its thread).
        target_existed = target.exists()
        await asyncio.to_thread(_place_file, received.path, target)
    except BaseException:
        if target_existed is False:
            with contextlib.suppress(OSError):
                target.unlink(missing_ok=True)
        await session.rollback()
        raise

    await session.commit()
    logger.info(
        "document_received",
        document_id=str(document_id),
        correlation_id=str(correlation_id),
        sha256=received.sha256,
        content_type=file_type.content_type,
        size_bytes=received.size,
    )
    return IngestResult(
        document_id=document_id,
        status=DocumentStatus.RECEIVED,
        duplicate=False,
        sha256=received.sha256,
        stored_path=stored_path,
    )
