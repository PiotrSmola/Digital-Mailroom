"""`POST /api/documents` against the real app, a scratch database and a temporary DATA_DIR."""

import os
import uuid
from collections.abc import AsyncIterator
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
MAX_UPLOAD_BYTES = 4096


def pdf_bytes(size: int = 200) -> bytes:
    body = b"%PDF-1.4\n%" + os.urandom(size).hex().encode()
    return body[:size]


@pytest.fixture
def upload_settings(migrated_database: Settings, tmp_path: Path) -> Settings:
    return migrated_database.model_copy(
        update={"data_dir": tmp_path, "max_upload_bytes": MAX_UPLOAD_BYTES}
    )


@pytest.fixture
async def upload_app(upload_settings: Settings) -> AsyncIterator[FastAPI]:
    application = create_app(upload_settings)
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def http(
    upload_app: FastAPI, admin_headers: dict[str, str]
) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=upload_app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver", headers=admin_headers
    ) as client:
        yield client


async def _counts(settings: Settings) -> tuple[int, int]:
    engine = create_engine(settings)
    try:
        async with create_session_factory(engine)() as session:
            documents = await session.scalar(select(func.count()).select_from(Document))
            outbox = await session.scalar(select(func.count()).select_from(OutboxMessage))
    finally:
        await engine.dispose()
    return documents or 0, outbox or 0


def _stored_files(data_dir: Path) -> list[Path]:
    return sorted(path for path in data_dir.rglob("*") if path.is_file())


async def test_upload_is_accepted_and_a_duplicate_is_a_conflict(
    http: httpx.AsyncClient, upload_settings: Settings
) -> None:
    content = pdf_bytes()

    response = await http.post(URL, files={"file": ("Faktura 1.pdf", content, "application/pdf")})

    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "RECEIVED"
    document_id = uuid.UUID(body["id"])
    assert await _counts(upload_settings) == (1, 2)
    files = _stored_files(upload_settings.data_dir)
    assert len(files) == 1
    assert files[0].read_bytes() == content

    again = await http.post(URL, files={"file": ("copy.pdf", content, "application/pdf")})

    assert again.status_code == 409
    assert again.json() == {"code": "duplicate_document", "id": str(document_id)}
    assert await _counts(upload_settings) == (1, 2)
    assert _stored_files(upload_settings.data_dir) == files


async def test_file_name_is_stored_for_display_only(
    http: httpx.AsyncClient, upload_settings: Settings
) -> None:
    response = await http.post(
        URL, files={"file": ("../../Zażółć faktura.pdf", pdf_bytes(), "application/pdf")}
    )

    assert response.status_code == 202
    engine = create_engine(upload_settings)
    try:
        async with create_session_factory(engine)() as session:
            document = await session.get_one(Document, uuid.UUID(response.json()["id"]))
    finally:
        await engine.dispose()
    assert document.original_filename == "Zażółć faktura.pdf"
    assert document.stored_path.startswith("documents/")


async def test_other_form_fields_are_ignored(http: httpx.AsyncClient) -> None:
    response = await http.post(
        URL,
        data={"comment": "x" * 100},
        files={"file": ("a.pdf", pdf_bytes(), "application/pdf")},
    )

    assert response.status_code == 202


async def test_too_large_file_is_413_and_leaves_nothing(
    http: httpx.AsyncClient, upload_settings: Settings
) -> None:
    response = await http.post(
        URL, files={"file": ("big.pdf", pdf_bytes(MAX_UPLOAD_BYTES + 1), "application/pdf")}
    )

    assert response.status_code == 413
    assert response.json() == {"code": "file_too_large", "details": {"maxBytes": MAX_UPLOAD_BYTES}}
    assert await _counts(upload_settings) == (0, 0)
    assert _stored_files(upload_settings.data_dir) == []


async def test_declared_length_far_over_the_limit_is_refused_before_reading(
    http: httpx.AsyncClient,
) -> None:
    content = pdf_bytes(MAX_UPLOAD_BYTES + MULTIPART_OVERHEAD_BYTES + 1)

    response = await http.post(URL, files={"file": ("huge.pdf", content, "application/pdf")})

    assert response.status_code == 413
    assert response.json() == {"code": "file_too_large", "details": {"maxBytes": MAX_UPLOAD_BYTES}}


async def test_unsupported_type_is_415(http: httpx.AsyncClient, upload_settings: Settings) -> None:
    response = await http.post(
        URL, files={"file": ("invoice.pdf", b"MZ\x90\x00" + os.urandom(100), "application/pdf")}
    )

    assert response.status_code == 415
    assert response.json() == {"code": "unsupported_file_type"}
    assert await _counts(upload_settings) == (0, 0)
    assert _stored_files(upload_settings.data_dir) == []


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"data": {"note": "no file here"}, "files": {"other": ("a.txt", b"x")}}, "missing_file"),
        ({"files": {"file": ("", b"", "application/octet-stream")}}, "missing_file"),
        ({"files": {"file": ("empty.pdf", b"", "application/pdf")}}, "empty_file"),
        ({"json": {"file": "not multipart"}}, "invalid_upload"),
        (
            {
                "files": [
                    ("file", ("a.pdf", pdf_bytes(), "application/pdf")),
                    ("file", ("b.pdf", pdf_bytes(), "application/pdf")),
                ]
            },
            "invalid_upload",
        ),
    ],
)
async def test_bad_requests_are_400_with_a_code(
    http: httpx.AsyncClient, upload_settings: Settings, kwargs: dict[str, object], code: str
) -> None:
    response = await http.post(URL, **kwargs)  # type: ignore[arg-type]

    assert response.status_code == 400
    assert response.json() == {"code": code}
    assert await _counts(upload_settings) == (0, 0)
    assert _stored_files(upload_settings.data_dir) == []


async def test_truncated_multipart_body_is_400(http: httpx.AsyncClient) -> None:
    body = (
        b"--XyZ\r\n"
        b'Content-Disposition: form-data; name="file"; filename="a.pdf"\r\n'
        b"Content-Type: application/pdf\r\n\r\n"
        b"%PDF-1.4 and then the connection ends"
    )

    response = await http.post(
        URL, content=body, headers={"content-type": "multipart/form-data; boundary=XyZ"}
    )

    assert response.status_code == 400
    assert response.json() == {"code": "invalid_upload"}


async def test_upload_is_documented_in_openapi(http: httpx.AsyncClient) -> None:
    schema = (await http.get("/openapi.json")).json()

    operation = schema["paths"][URL]["post"]
    body = operation["requestBody"]["content"]["multipart/form-data"]["schema"]
    assert body["required"] == ["file"]
    assert body["properties"]["file"]["format"] == "binary"
    assert {"202", "400", "409", "413", "415"} <= set(operation["responses"])
