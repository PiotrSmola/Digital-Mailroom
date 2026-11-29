"""`POST /api/documents` against the contract: auth, 202, 409 with a top-level `id`, the
size limit with `details.maxBytes`, accepted types (KSeF XML in UTF-16 included)."""

import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from test_api_rest_support import RestEnv, rest_env

from digital_mailroom.config import Settings
from digital_mailroom.domain.document import ContentKind
from digital_mailroom.messaging.messages import DocumentEvent
from digital_mailroom.messaging.topology import EVENTS_EXCHANGE
from digital_mailroom.pipeline.stages.text import read_content

URL = "/api/documents"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "ksef" / "official"


@pytest.fixture
async def env(migrated_database: Settings, tmp_path: Path) -> AsyncIterator[RestEnv]:
    async with rest_env(migrated_database, tmp_path) as environment:
        yield environment


def ksef_utf16(encoding: str) -> bytes:
    """An official FA(3) sample re-encoded as UTF-16 with a byte order mark."""
    text = (FIXTURES / "FA_3_Przyklad_1.xml").read_text("utf-8").lstrip("﻿")
    declaration_end = text.index("?>") + 2
    body = '<?xml version="1.0" encoding="UTF-16"?>' + text[declaration_end:]
    bom = b"\xff\xfe" if encoding == "utf-16-le" else b"\xfe\xff"
    return bom + body.encode(encoding)


async def test_upload_needs_authentication(env: RestEnv) -> None:
    response = await env.http.post(URL, files={"file": ("a.pdf", b"%PDF-1.4 x", "application/pdf")})

    assert response.status_code == 401
    assert response.json() == {"code": "not_authenticated"}


async def test_upload_records_the_uploader(env: RestEnv) -> None:
    response = await env.http.post(
        URL,
        files={"file": ("a.pdf", b"%PDF-1.4 " + uuid.uuid4().bytes, "application/pdf")},
        headers=env.trainee.headers,
    )

    assert response.status_code == 202
    body = response.json()
    assert set(body) == {"id", "status"}
    assert body["status"] == "RECEIVED"
    document = await env.document(uuid.UUID(body["id"]))
    assert document.uploaded_by == env.trainee.id
    [event] = [
        DocumentEvent.model_validate(row.payload)
        for row in await env.outbox()
        if row.exchange == EVENTS_EXCHANGE
    ]
    assert (event.version, event.uploaded_by) == (1, env.trainee.id)
    # The uploader sees their document while it has no department.
    file = await env.http.get(f"/api/documents/{body['id']}/file", headers=env.trainee.headers)
    assert file.status_code == 200


async def test_duplicate_has_a_top_level_id_even_outside_the_scope(env: RestEnv) -> None:
    content = b"%PDF-1.4 " + uuid.uuid4().bytes
    first = await env.http.post(
        URL, files={"file": ("a.pdf", content, "application/pdf")}, headers=env.admin.headers
    )

    again = await env.http.post(
        URL, files={"file": ("b.pdf", content, "application/pdf")}, headers=env.trainee.headers
    )

    assert again.status_code == 409
    assert again.json() == {"code": "duplicate_document", "id": first.json()["id"]}


async def test_too_large_reports_the_limit(env: RestEnv) -> None:
    limit = env.settings.max_upload_bytes
    content = b"%PDF-1.4 " + b"0" * limit

    response = await env.http.post(
        URL, files={"file": ("big.pdf", content, "application/pdf")}, headers=env.admin.headers
    )

    assert limit == 10 * 1024 * 1024  # the contract's default
    assert response.status_code == 413
    assert response.json() == {"code": "file_too_large", "details": {"maxBytes": limit}}


async def test_unsupported_and_empty_files(env: RestEnv) -> None:
    text = await env.http.post(
        URL, files={"file": ("a.txt", b"hello", "text/plain")}, headers=env.admin.headers
    )
    empty = await env.http.post(
        URL, files={"file": ("a.pdf", b"", "application/pdf")}, headers=env.admin.headers
    )
    missing = await env.http.post(
        URL, files={"other": ("a.pdf", b"%PDF-1.4", "application/pdf")}, headers=env.admin.headers
    )

    assert (text.status_code, text.json()) == (415, {"code": "unsupported_file_type"})
    assert (empty.status_code, empty.json()) == (400, {"code": "empty_file"})
    assert (missing.status_code, missing.json()) == (400, {"code": "missing_file"})


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
async def test_ksef_xml_in_utf16_is_accepted_and_readable(env: RestEnv, encoding: str) -> None:
    content = ksef_utf16(encoding)

    response = await env.http.post(
        URL, files={"file": ("faktura.xml", content, "text/xml")}, headers=env.admin.headers
    )

    assert response.status_code == 202, response.text
    document = await env.document(uuid.UUID(response.json()["id"]))
    assert document.content_type == "application/xml"
    stored = (env.data_dir / document.stored_path).read_bytes()
    assert stored == content
    kind, text = read_content(stored, document.content_type)  # the text stage reads it
    assert (kind, text) == (ContentKind.XML, None)
