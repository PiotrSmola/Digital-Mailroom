"""`POST /api/documents`: upload one document (multipart/form-data, field `file`).

The body is parsed as a stream (python-multipart's push parser on `request.stream()`)
instead of through FastAPI's `UploadFile`, which would spool the whole upload to disk
before the handler runs: here the size limit applies while the bytes arrive.

Errors are `{"code": ...}` only; the panel turns codes into text.
"""

import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from datetime import UTC, datetime
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from python_multipart.exceptions import FormParserError
from python_multipart.multipart import MultipartParser, parse_options_header
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import ClientDisconnect

from digital_mailroom.config import Settings
from digital_mailroom.db.session import create_session_factory
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.intake import (
    EmptyFileError,
    FileTooLargeError,
    IntakeError,
    UnsupportedFileTypeError,
    ingest,
)
from digital_mailroom.log import get_logger

logger = get_logger(__name__)

router = APIRouter(prefix="/documents", tags=["documents"])

FILE_FIELD: Final = "file"
# Room for the multipart framing and small extra fields on top of the file itself.
MULTIPART_OVERHEAD_BYTES: Final = 64 * 1024

# Error codes of this endpoint (besides IntakeError.code values).
DUPLICATE_DOCUMENT: Final = "duplicate_document"
MISSING_FILE: Final = "missing_file"
INVALID_UPLOAD: Final = "invalid_upload"

_STATUS_FOR_INTAKE_ERROR: Final[dict[type[IntakeError], int]] = {
    FileTooLargeError: status.HTTP_413_CONTENT_TOO_LARGE,
    UnsupportedFileTypeError: status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
    EmptyFileError: status.HTTP_400_BAD_REQUEST,
}


# --------------------------------------------------------------------------- schemas


class DocumentAccepted(BaseModel):
    id: uuid.UUID
    status: DocumentStatus


class ErrorResponse(BaseModel):
    code: str


class DuplicateDocumentResponse(BaseModel):
    code: Literal["duplicate_document"]
    id: uuid.UUID


_UPLOAD_REQUEST_BODY: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": [FILE_FIELD],
                    "properties": {
                        FILE_FIELD: {
                            "type": "string",
                            "format": "binary",
                            "description": "PDF, JPEG, PNG, XML (KSeF) or e-mail (.eml).",
                        }
                    },
                }
            }
        },
    }
}


# ------------------------------------------------------------------ streaming upload


class UploadError(Exception):
    """The request is not a usable upload (400 with `code`)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class StreamingUpload:
    """Reads the `file` part of a multipart/form-data request as it arrives.

    `open_file()` reads up to the file part's headers (its name and type are then
    known); `chunks()` yields the file's bytes and afterwards reads the rest of the body,
    refusing a second `file` part or a malformed body. The whole body is capped at
    `max_body` bytes (`FileTooLargeError`).
    """

    def __init__(self, request: Request, *, max_body: int) -> None:
        media_type, options = parse_options_header(request.headers.get("content-type"))
        boundary = options.get(b"boundary")
        if media_type != b"multipart/form-data" or not boundary:
            raise UploadError(INVALID_UPLOAD)
        self._stream = request.stream().__aiter__()
        self._max_body = max_body
        self._received = 0
        try:
            self._parser = MultipartParser(
                boundary,
                {
                    "on_part_begin": self._on_part_begin,
                    "on_header_field": self._on_header_field,
                    "on_header_value": self._on_header_value,
                    "on_header_end": self._on_header_end,
                    "on_headers_finished": self._on_headers_finished,
                    "on_part_data": self._on_part_data,
                    "on_part_end": self._on_part_end,
                    "on_end": self._on_end,
                },
            )
        except FormParserError:
            raise UploadError(INVALID_UPLOAD) from None
        self.filename: str | None = None
        self.content_type: str | None = None
        self._header_field = bytearray()
        self._header_value = bytearray()
        self._headers: dict[bytes, bytes] = {}
        self._in_file = False
        self._file_parts = 0
        self._file_ended = False
        self._ended = False
        self._pending: list[bytes] = []

    # parser callbacks
    def _on_part_begin(self) -> None:
        self._headers = {}

    def _on_header_field(self, data: bytes, start: int, end: int) -> None:
        self._header_field += data[start:end]

    def _on_header_value(self, data: bytes, start: int, end: int) -> None:
        self._header_value += data[start:end]

    def _on_header_end(self) -> None:
        self._headers[bytes(self._header_field).lower()] = bytes(self._header_value)
        self._header_field.clear()
        self._header_value.clear()

    def _on_headers_finished(self) -> None:
        _, options = parse_options_header(self._headers.get(b"content-disposition"))
        if options.get(b"name") != FILE_FIELD.encode():
            return
        self._file_parts += 1
        if self._file_parts > 1:
            raise UploadError(INVALID_UPLOAD)  # one document per request
        self._in_file = True
        raw_name = options.get(b"filename")
        # Header bytes come in as latin-1; browsers send UTF-8 file names.
        self.filename = raw_name.decode("utf-8", "replace") if raw_name is not None else None
        part_type = self._headers.get(b"content-type")
        self.content_type = part_type.decode("latin-1") if part_type else None

    def _on_part_data(self, data: bytes, start: int, end: int) -> None:
        if self._in_file:
            self._pending.append(bytes(data[start:end]))

    def _on_part_end(self) -> None:
        if self._in_file:
            self._in_file = False
            self._file_ended = True

    def _on_end(self) -> None:
        self._ended = True

    async def _feed(self) -> bool:
        """Parse the next piece of the body; False once the body is exhausted."""
        try:
            chunk = await anext(self._stream)
        except StopAsyncIteration:
            if not self._ended:
                raise UploadError(INVALID_UPLOAD) from None  # truncated body
            return False
        self._received += len(chunk)
        if self._received > self._max_body:
            raise FileTooLargeError(f"request body exceeds {self._max_body} bytes")
        try:
            self._parser.write(chunk)
        except FormParserError:
            raise UploadError(INVALID_UPLOAD) from None
        return True

    async def open_file(self) -> bool:
        """Read up to the start of the `file` part; False if the body has none."""
        while self._file_parts == 0:
            if self._ended or not await self._feed():
                return False
        return True

    async def chunks(self) -> AsyncGenerator[bytes]:
        while True:
            if self._pending:
                pending, self._pending = self._pending, []
                yield b"".join(pending)
            if self._file_ended:
                break
            if not await self._feed():
                raise UploadError(INVALID_UPLOAD)
        while not self._ended and await self._feed():
            self._pending.clear()  # data of later parts is not ours


# -------------------------------------------------------------------- dependencies


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


async def _session(request: Request) -> AsyncIterator[AsyncSession]:
    async with create_session_factory(request.app.state.engine)() as session:
        yield session


def _error(status_code: int, code: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"code": code})


# ------------------------------------------------------------------------ endpoint


@router.post(
    "",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DocumentAccepted,
    summary="Upload a document",
    openapi_extra=_UPLOAD_REQUEST_BODY,
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "model": ErrorResponse,
            "description": "`missing_file`, `empty_file` or `invalid_upload`.",
        },
        status.HTTP_409_CONFLICT: {
            "model": DuplicateDocumentResponse,
            "description": "The same bytes were uploaded before; `id` is that document.",
        },
        status.HTTP_413_CONTENT_TOO_LARGE: {
            "model": ErrorResponse,
            "description": "`file_too_large`: over `MAX_UPLOAD_BYTES`.",
        },
        status.HTTP_415_UNSUPPORTED_MEDIA_TYPE: {
            "model": ErrorResponse,
            "description": "`unsupported_file_type`: not a PDF, JPEG, PNG, XML or .eml.",
        },
    },
)
async def upload_document(
    request: Request,
    settings: Annotated[Settings, Depends(_settings)],
    session: Annotated[AsyncSession, Depends(_session)],
) -> DocumentAccepted | JSONResponse:
    """Receive one document and queue it for processing.

    The file's type is decided from its content; the stored name is for display only.
    Answers `202` with the new document's id once the file is stored and its first
    pipeline step is queued; processing continues in the background.

    The endpoint is open for now: authentication and per-role access arrive with the
    login flow (stage 4).
    """
    max_bytes = settings.max_upload_bytes
    max_body = max_bytes + MULTIPART_OVERHEAD_BYTES
    declared_length = request.headers.get("content-length", "")
    if declared_length.isdigit() and int(declared_length) > max_body:
        return _error(status.HTTP_413_CONTENT_TOO_LARGE, FileTooLargeError.code)

    try:
        upload = StreamingUpload(request, max_body=max_body)
        if not await upload.open_file() or not upload.filename:
            # No `file` part, a `file` field that is not a file (no file name), or a
            # form submitted without choosing a file (empty file name).
            return _error(status.HTTP_400_BAD_REQUEST, MISSING_FILE)
        async with aclosing(upload.chunks()) as chunks:
            result = await ingest(
                session,
                data_dir=settings.data_dir,
                filename=upload.filename,
                content=chunks,
                content_type=upload.content_type,
                now=datetime.now(UTC),
                max_bytes=max_bytes,
            )
    except UploadError as exc:
        return _error(status.HTTP_400_BAD_REQUEST, exc.code)
    except IntakeError as exc:
        status_code = _STATUS_FOR_INTAKE_ERROR.get(type(exc), status.HTTP_400_BAD_REQUEST)
        logger.info("upload_refused", code=exc.code)
        return _error(status_code, exc.code)
    except ClientDisconnect:
        logger.info("upload_aborted_by_client")
        return _error(status.HTTP_400_BAD_REQUEST, INVALID_UPLOAD)

    if result.duplicate:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"code": DUPLICATE_DOCUMENT, "id": str(result.document_id)},
        )
    return DocumentAccepted(id=result.document_id, status=result.status)
