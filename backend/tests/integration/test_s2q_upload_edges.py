"""Intake edge cases through `POST /api/documents`: content sniffing against the file name,
the size limit while streaming, hostile file names, the reference date.

Scratch database and temporary DATA_DIR; no broker is needed (the outbox is only written).
"""

import os
import unicodedata
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from digital_mailroom.api.app import create_app
from digital_mailroom.api.rest.documents import MULTIPART_OVERHEAD_BYTES
from digital_mailroom.config import Settings
from digital_mailroom.db.models import Document, OutboxMessage
from digital_mailroom.db.session import create_engine, create_session_factory

URL = "/api/documents"
LIMIT = 4096

PDF_HEAD = b"%PDF-1.4\n"
JPEG_HEAD = b"\xff\xd8\xff\xe0\x00\x10JFIF"
PNG_HEAD = b"\x89PNG\r\n\x1a\n"
XML_BODY = b"<Faktura><Fa/></Faktura>"
EML = b"From: a@b.example\r\nSubject: hi\r\n\r\nbody\r\n"


def unique(head: bytes, size: int = 200) -> bytes:
    """`head` followed by random bytes, so that every upload has its own digest."""
    return head + os.urandom(size)


@pytest.fixture
def upload_settings(migrated_database: Settings, tmp_path: Path) -> Settings:
    return migrated_database.model_copy(update={"data_dir": tmp_path, "max_upload_bytes": LIMIT})


@pytest.fixture
async def http(
    upload_settings: Settings, admin_headers: dict[str, str]
) -> AsyncIterator[httpx.AsyncClient]:
    application: FastAPI = create_app(upload_settings)
    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver", headers=admin_headers
        ) as client:
            yield client


async def _documents(settings: Settings) -> list[Document]:
    engine = create_engine(settings)
    try:
        async with create_session_factory(engine)() as session:
            return list(await session.scalars(select(Document).order_by(Document.created_at)))
    finally:
        await engine.dispose()


async def _outbox_count(settings: Settings) -> int:
    engine = create_engine(settings)
    try:
        async with create_session_factory(engine)() as session:
            return int(await session.scalar(select(func.count()).select_from(OutboxMessage)) or 0)
    finally:
        await engine.dispose()


def _files(data_dir: Path) -> list[Path]:
    return sorted(path for path in data_dir.rglob("*") if path.is_file())


# ------------------------------------------------------------------ sniffing vs the name


BOM_XML = b"\xef\xbb\xbf \r\n\n" + b'<?xml version="1.0"?><Faktura/>'
XML_DECLARED = b'<?xml version="1.0" encoding="UTF-8"?><Faktura><Fa/></Faktura>'


@pytest.mark.parametrize(
    ("name", "declared", "data", "extension", "stored_type"),
    [
        ("scan.jpg", "image/jpeg", PDF_HEAD + b"x" * 100, ".pdf", "application/pdf"),
        ("scan.pdf", "application/pdf", JPEG_HEAD + b"x" * 100, ".jpg", "image/jpeg"),
        ("notes.txt", "text/plain", PNG_HEAD + b"x" * 100, ".png", "image/png"),
        ("faktura.xml", "text/xml", XML_DECLARED, ".xml", "application/xml"),
        # No declaration: the .xml extension decides (also in upper case).
        ("faktura.xml", "application/xml", XML_BODY, ".xml", "application/xml"),
        ("FAKTURA.XML", "application/octet-stream", XML_BODY, ".xml", "application/xml"),
        # A declaration is enough without any extension, with a BOM and blank lines first.
        ("noext", "application/octet-stream", BOM_XML, ".xml", "application/xml"),
        ("anything.bin", "", XML_DECLARED, ".xml", "application/xml"),
        ("m.eml", "application/octet-stream", EML, ".eml", "message/rfc822"),
        ("m.EML", "", EML, ".eml", "message/rfc822"),
        ("m.txt", "message/rfc822", EML, ".eml", "message/rfc822"),
        ("m.txt", "message/rfc822; charset=utf-8", EML, ".eml", "message/rfc822"),
    ],
)
async def test_the_type_comes_from_the_content(
    http: httpx.AsyncClient,
    upload_settings: Settings,
    name: str,
    declared: str,
    data: bytes,
    extension: str,
    stored_type: str,
) -> None:
    response = await http.post(URL, files={"file": (name, data, declared)})
    assert response.status_code == 202, response.text
    [document] = await _documents(upload_settings)
    assert document.stored_path.endswith(extension)
    assert document.content_type == stored_type
    assert (upload_settings.data_dir / document.stored_path).read_bytes() == data


@pytest.mark.parametrize(
    ("name", "declared", "data"),
    [
        ("faktura.txt", "text/xml", b"<Faktura><Fa/></Faktura>"),  # XML needs a declaration or .xml
        ("faktura.xml", "text/xml", b"not xml at all"),
        ("doc.xml", "application/xml", b"<!DOCTYPE html><html></html>"),
        ("mail.txt", "text/plain", EML),  # mail needs .eml or message/rfc822
        ("mail.eml", "message/rfc822", b"just a text file\r\n"),
        ("mail.eml", "message/rfc822", b"X-Odd: only\r\n\r\nbody"),  # no common mail header
        ("mail.xml", "application/xml", EML),
        ("a.pdf", "application/pdf", b"MZ\x90\x00\x03\x00\x00\x00"),
        ("a.xml", "application/xml", b"PK\x03\x04" + b"\x00" * 30),
        ("a.pdf", "application/pdf", b"   %PDF-1.4"),  # the magic must be the first bytes
        ("a.jpg", "image/jpeg", b"\xff\xd8"),  # truncated signature
        ("a.png", "image/png", b"\x89PNG\r\n"),
    ],
)
async def test_other_content_is_refused_whatever_the_name_says(
    http: httpx.AsyncClient, upload_settings: Settings, name: str, declared: str, data: bytes
) -> None:
    response = await http.post(URL, files={"file": (name, data, declared)})
    assert (response.status_code, response.json()) == (415, {"code": "unsupported_file_type"})
    assert await _documents(upload_settings) == []
    assert await _outbox_count(upload_settings) == 0
    assert _files(upload_settings.data_dir) == []


async def test_empty_file_and_empty_name(
    http: httpx.AsyncClient, upload_settings: Settings
) -> None:
    response = await http.post(URL, files={"file": ("a.pdf", b"", "application/pdf")})
    assert (response.status_code, response.json()) == (400, {"code": "empty_file"})
    response = await http.post(URL, files={"file": ("", unique(PDF_HEAD), "application/pdf")})
    assert (response.status_code, response.json()) == (400, {"code": "missing_file"})
    assert _files(upload_settings.data_dir) == []


# ---------------------------------------------------------------------- size limit


def _multipart_stream(
    boundary: str, name: str, pieces: AsyncIterator[bytes]
) -> AsyncIterator[bytes]:
    async def body() -> AsyncIterator[bytes]:
        yield (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
            "Content-Type: application/pdf\r\n\r\n"
        ).encode()
        async for piece in pieces:
            yield piece
        yield f"\r\n--{boundary}--\r\n".encode()

    return body()


class _Counter:
    def __init__(self, total: int, head: bytes = b"", chunk: int = 64 * 1024) -> None:
        self.total = total
        self.head = head
        self.chunk = chunk
        self.pulled = 0

    async def pieces(self) -> AsyncIterator[bytes]:
        first = True
        sent = 0
        while sent < self.total:
            size = min(self.chunk, self.total - sent)
            data = (self.head if first else b"") + b"A" * size
            first = False
            sent += size
            self.pulled += len(data)
            yield data


async def test_oversize_body_is_refused_without_reading_it_all(
    http: httpx.AsyncClient, upload_settings: Settings
) -> None:
    boundary = uuid.uuid4().hex
    counter = _Counter(total=200 * 1024 * 1024, head=PDF_HEAD)  # 200 MB if read to the end
    response = await http.post(
        URL,
        content=_multipart_stream(boundary, "big.pdf", counter.pieces()),
        headers={"content-type": f"multipart/form-data; boundary={boundary}"},
    )
    assert (response.status_code, response.json()) == (
        413,
        {"code": "file_too_large", "details": {"maxBytes": LIMIT}},
    )
    # The limit is 4 KiB: reading stops within a couple of chunks, not at 200 MB.
    assert counter.pulled <= LIMIT + MULTIPART_OVERHEAD_BYTES + 2 * counter.chunk, counter.pulled
    assert await _documents(upload_settings) == []
    assert await _outbox_count(upload_settings) == 0
    assert _files(upload_settings.data_dir) == []


async def test_a_small_file_followed_by_a_huge_part_is_refused_too(
    http: httpx.AsyncClient, upload_settings: Settings
) -> None:
    boundary = uuid.uuid4().hex
    counter = _Counter(total=200 * 1024 * 1024)

    async def body() -> AsyncIterator[bytes]:
        yield (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a.pdf"\r\n'
            "Content-Type: application/pdf\r\n\r\n"
        ).encode()
        yield unique(PDF_HEAD)
        yield (f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="junk"\r\n\r\n').encode()
        async for piece in counter.pieces():
            yield piece
        yield f"\r\n--{boundary}--\r\n".encode()

    response = await http.post(
        URL,
        content=body(),
        headers={"content-type": f"multipart/form-data; boundary={boundary}"},
    )
    assert response.status_code == 413, response.text
    assert counter.pulled <= MULTIPART_OVERHEAD_BYTES + LIMIT + 2 * counter.chunk, counter.pulled
    # The document was not created: the request as a whole is refused.
    assert await _documents(upload_settings) == []
    assert _files(upload_settings.data_dir) == []


async def test_exactly_the_limit_passes_and_one_byte_more_does_not(
    http: httpx.AsyncClient, upload_settings: Settings
) -> None:
    ok = unique(PDF_HEAD, LIMIT - len(PDF_HEAD))
    assert len(ok) == LIMIT
    assert (
        await http.post(URL, files={"file": ("a.pdf", ok, "application/pdf")})
    ).status_code == 202
    over = unique(PDF_HEAD, LIMIT + 1 - len(PDF_HEAD))
    response = await http.post(URL, files={"file": ("b.pdf", over, "application/pdf")})
    assert response.status_code == 413
    assert len(await _documents(upload_settings)) == 1


# ------------------------------------------------------------------- hostile file names

HOSTILE = [
    "../../../etc/passwd.pdf",
    "..\\..\\windows\\system32\\evil.pdf",
    "/absolute/path/evil.pdf",
    "C:\\Users\\victim\\doc.pdf",
    "a\x00b.pdf",
    "\x00",
    "\u202egnp.exe.pdf",
    "invoice\u202e\u2066fdp.exe",
    "zero\u200bwidth\ufeff.pdf",
    "tab\tnew\nline\r.pdf",
    "x" * 5000 + ".pdf",
    "y" * 3500 + ".pdf",
    "ą" * 400 + ".pdf",
    "." * 300,
    "..",
    ".",
    "   ",
    "con.pdf",
    "name with spaces and 'quotes'; semi=colon.pdf",
    "e\u0301.pdf",  # decomposed e + acute
    "%2e%2e%2fescape.pdf",
    "file\u2028line.pdf",
]


@pytest.mark.parametrize("name", HOSTILE, ids=lambda n: repr(n)[:40])
async def test_hostile_file_names_are_harmless(
    http: httpx.AsyncClient, upload_settings: Settings, tmp_path: Path, name: str
) -> None:
    data = unique(PDF_HEAD)
    response = await http.post(URL, files={"file": (name, data, "application/pdf")})
    if response.status_code == 400:
        # An unusable name (or a header over python-multipart's 4 KiB) is refused, never
        # half-stored.
        assert response.json()["code"] in {"missing_file", "invalid_upload"}
        assert await _documents(upload_settings) == []
        return
    assert response.status_code == 202, (response.status_code, response.text)
    [document] = await _documents(upload_settings)
    shown = document.original_filename
    assert 0 < len(shown) <= 255
    assert "/" not in shown and "\\" not in shown
    assert shown not in (".", "..")
    assert all(unicodedata.category(ch)[0] != "C" for ch in shown), repr(shown)
    assert shown == unicodedata.normalize("NFC", shown)
    # The stored path is built from the digest only, and stays inside DATA_DIR.
    assert document.stored_path == f"documents/{document.sha256[:2]}/{document.sha256}.pdf"
    stored = _files(upload_settings.data_dir)
    assert stored == [upload_settings.data_dir / document.stored_path]
    assert {p.name for p in tmp_path.parent.iterdir()} >= {tmp_path.name}
    assert not (tmp_path.parent / "etc").exists()


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("../../../etc/passwd.pdf", "passwd.pdf"),
        ("..\\..\\x\\evil.pdf", "evil.pdf"),
        ("C:\\Users\\victim\\doc.pdf", "doc.pdf"),
        ("a\x00b.pdf", "a%00b.pdf"),  # httpx percent-encodes it; the raw byte is tested below
        ("\u202egnp.exe.pdf", "gnp.exe.pdf"),
        ("..", "document.pdf"),
        ("   ", "document.pdf"),
    ],
)
async def test_the_displayed_name_is_the_last_component_without_control_characters(
    http: httpx.AsyncClient, upload_settings: Settings, raw: str, shown: str
) -> None:
    response = await http.post(URL, files={"file": (raw, unique(PDF_HEAD), "application/pdf")})
    assert response.status_code == 202, response.text
    [document] = await _documents(upload_settings)
    assert document.original_filename == shown


async def test_a_raw_nul_in_the_file_name_header_is_dropped(
    http: httpx.AsyncClient, upload_settings: Settings
) -> None:
    boundary = uuid.uuid4().hex
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a'.encode()
        + b"\x00"
        + b'b.pdf"\r\nContent-Type: application/pdf\r\n\r\n'
        + unique(PDF_HEAD)
        + f"\r\n--{boundary}--\r\n".encode()
    )
    response = await http.post(
        URL, content=body, headers={"content-type": f"multipart/form-data; boundary={boundary}"}
    )
    assert response.status_code == 202, response.text
    [document] = await _documents(upload_settings)
    assert document.original_filename == "ab.pdf"


async def test_a_long_name_keeps_its_extension(
    http: httpx.AsyncClient, upload_settings: Settings
) -> None:
    response = await http.post(
        URL, files={"file": ("n" * 1000 + ".pdf", unique(PDF_HEAD), "application/pdf")}
    )
    assert response.status_code == 202
    [document] = await _documents(upload_settings)
    assert len(document.original_filename) == 255
    assert document.original_filename.endswith(".pdf")


# ------------------------------------------------------------------- reference date


def _frozen(instant: datetime) -> type[datetime]:
    class Frozen(datetime):
        @classmethod
        def now(cls, tz: object = None) -> "Frozen":
            assert tz is not None
            return instant.astimezone(tz)  # type: ignore[arg-type,return-value]

    return Frozen


@pytest.mark.parametrize(
    ("utc_instant", "reference"),
    [
        (datetime(2026, 12, 31, 22, 59, tzinfo=UTC), date(2026, 12, 31)),  # 23:59 in Warsaw
        (datetime(2026, 12, 31, 23, 0, tzinfo=UTC), date(2027, 1, 1)),  # midnight in Warsaw
        (datetime(2026, 6, 30, 21, 59, tzinfo=UTC), date(2026, 6, 30)),  # 23:59 CEST
        (datetime(2026, 6, 30, 22, 0, tzinfo=UTC), date(2026, 7, 1)),  # 00:00 CEST
        (datetime(2026, 3, 28, 23, 30, tzinfo=UTC), date(2026, 3, 29)),  # before the DST jump
        (datetime(2026, 10, 25, 23, 30, tzinfo=UTC), date(2026, 10, 26)),  # after the DST fall
    ],
)
async def test_reference_date_is_the_intake_date_in_warsaw_whatever_the_server_clock(
    http: httpx.AsyncClient,
    upload_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    utc_instant: datetime,
    reference: date,
) -> None:
    monkeypatch.setattr("digital_mailroom.api.rest.documents.datetime", _frozen(utc_instant))
    response = await http.post(URL, files={"file": ("a.pdf", unique(PDF_HEAD), "application/pdf")})
    assert response.status_code == 202
    [document] = await _documents(upload_settings)
    assert document.reference_date == reference
