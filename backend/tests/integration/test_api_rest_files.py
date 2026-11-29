"""`GET /api/documents/{id}/file` and `GET /api/documents/{id}/pages/{n}.png`.

Headers (disposition, nosniff, CSP for XML, ETag and revalidated caching, 304), scope,
and page previews: rendering in the killable child process, size bounds, EXIF
orientation, page bounds and the cache on DATA_DIR.
"""

import io
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from PIL import Image
from test_api_rest_support import RestEnv, rest_env

from digital_mailroom.config import Settings
from digital_mailroom.db.models import Department
from digital_mailroom.domain.document import ContentKind, DocType
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.review.previews import MAX_WIDTH, cached_page_path

XML = b'<?xml version="1.0" encoding="UTF-8"?><Faktura xmlns="http://crd.gov.pl/wzor/2025/06/25/13775/"/>'
EML = b"From: a@example.com\r\nSubject: Hello\r\n\r\n<html><script>alert(1)</script></html>\r\n"


@pytest.fixture
async def env(migrated_database: Settings, tmp_path: Path) -> AsyncIterator[RestEnv]:
    async with rest_env(migrated_database, tmp_path) as environment:
        yield environment


def pdf_bytes(*sizes: tuple[int, int], resolution: float = 72.0) -> bytes:
    """A PDF with one page per `(width, height)` in points (at the default resolution)."""
    pages = [
        Image.new("RGB", size, color)
        for size, color in zip(sizes, ["white", "red", "blue"], strict=False)
    ]
    buffer = io.BytesIO()
    pages[0].save(buffer, "PDF", save_all=True, append_images=pages[1:], resolution=resolution)
    return buffer.getvalue()


def jpeg_bytes(size: tuple[int, int], *, orientation: int | None = None) -> bytes:
    image = Image.new("RGB", size, "green")
    buffer = io.BytesIO()
    if orientation is None:
        image.save(buffer, "JPEG")
    else:
        exif = Image.Exif()
        exif[0x0112] = orientation
        image.save(buffer, "JPEG", exif=exif)
    return buffer.getvalue()


def png_size(content: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(content)) as image:
        assert image.format == "PNG"
        return image.size


async def add_file(env: RestEnv, content: bytes, content_type: str, **values: object) -> uuid.UUID:
    extension = {
        "application/pdf": ".pdf",
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "application/xml": ".xml",
        "message/rfc822": ".eml",
    }[content_type]
    defaults: dict[str, object] = {
        "content_type": content_type,
        "original_filename": f"Faktura łódź{extension}",
        "content_kind": ContentKind.IMAGE if content_type != "application/xml" else ContentKind.XML,
    }
    defaults.update(values)
    return await env.add_document(content=content, extension=extension, **defaults)


# -------------------------------------------------------------------------- file


async def test_pdf_is_inline_with_the_contract_headers(env: RestEnv) -> None:
    content = pdf_bytes((200, 100))
    document_id = await add_file(env, content, "application/pdf")
    sha256 = (await env.document(document_id)).sha256

    response = await env.http.get(f"/api/documents/{document_id}/file", headers=env.admin.headers)

    assert response.status_code == 200
    assert response.content == content
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "private, no-cache"
    assert response.headers["etag"] == f'"{sha256}"'
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("inline;")
    assert "filename*=UTF-8''Faktura%20%C5%82%C3%B3d%C5%BA.pdf" in disposition
    assert "content-security-policy" not in response.headers

    download = await env.http.get(
        f"/api/documents/{document_id}/file?download=1", headers=env.admin.headers
    )
    assert download.headers["content-disposition"].startswith("attachment;")


@pytest.mark.parametrize(
    ("content", "content_type"), [(XML, "application/xml"), (EML, "message/rfc822")]
)
async def test_xml_and_email_are_always_attachments(
    env: RestEnv, content: bytes, content_type: str
) -> None:
    document_id = await add_file(env, content, content_type)

    response = await env.http.get(f"/api/documents/{document_id}/file", headers=env.admin.headers)

    assert response.status_code == 200
    assert response.content == content
    assert response.headers["content-type"].startswith(content_type)
    assert response.headers["content-disposition"].startswith("attachment;")
    assert response.headers["x-content-type-options"] == "nosniff"
    if content_type == "application/xml":
        assert response.headers["content-security-policy"] == "sandbox; default-src 'none'"


async def test_if_none_match_answers_304(env: RestEnv) -> None:
    document_id = await add_file(env, pdf_bytes((100, 100)), "application/pdf")
    first = await env.http.get(f"/api/documents/{document_id}/file", headers=env.admin.headers)

    again = await env.http.get(
        f"/api/documents/{document_id}/file",
        headers={**env.admin.headers, "If-None-Match": first.headers["etag"]},
    )
    other = await env.http.get(
        f"/api/documents/{document_id}/file",
        headers={**env.admin.headers, "If-None-Match": '"something-else"'},
    )

    assert again.status_code == 304
    assert again.content == b""
    assert again.headers["etag"] == first.headers["etag"]
    assert again.headers["x-content-type-options"] == "nosniff"
    assert other.status_code == 200


async def test_file_scope_and_missing_documents(env: RestEnv) -> None:
    document_id = await add_file(env, pdf_bytes((100, 100)), "application/pdf")
    first = await env.http.get(f"/api/documents/{document_id}/file", headers=env.admin.headers)

    for path in (
        f"/api/documents/{document_id}/file",
        f"/api/documents/{uuid.uuid4()}/file",
        "/api/documents/nope/file",
    ):
        response = await env.http.get(
            path, headers={**env.trainee.headers, "If-None-Match": first.headers["etag"]}
        )
        assert response.status_code == 404  # never 304 for someone outside the scope
        assert response.json() == {"code": "document_not_found"}
        assert response.headers["x-content-type-options"] == "nosniff"
    unauthenticated = await env.http.get(f"/api/documents/{document_id}/file")
    assert unauthenticated.status_code == 401


async def test_reviewer_downloads_own_upload_without_department(env: RestEnv) -> None:
    document_id = await add_file(
        env,
        pdf_bytes((100, 100)),
        "application/pdf",
        status=DocumentStatus.RECEIVED,
        doc_type=None,
        department=None,
        uploaded_by=env.trainee.id,
    )

    own = await env.http.get(f"/api/documents/{document_id}/file", headers=env.trainee.headers)
    other = await env.http.get(f"/api/documents/{document_id}/file", headers=env.accounting.headers)

    assert own.status_code == 200
    assert other.status_code == 404


async def test_a_missing_stored_file_is_an_internal_error(env: RestEnv) -> None:
    document_id = await env.add_document(content_type="application/pdf")  # no file on disk

    response = await env.http.get(f"/api/documents/{document_id}/file", headers=env.admin.headers)

    assert response.status_code == 500
    assert response.json() == {"code": "internal_error"}


# ------------------------------------------------------------------------- pages


async def test_pdf_pages_are_rendered_and_cached(env: RestEnv) -> None:
    content = pdf_bytes((200, 100), (100, 200))
    document_id = await add_file(env, content, "application/pdf")
    sha256 = (await env.document(document_id)).sha256

    first = await env.http.get(
        f"/api/documents/{document_id}/pages/1.png", headers=env.admin.headers
    )
    second = await env.http.get(
        f"/api/documents/{document_id}/pages/2.png", headers=env.admin.headers
    )

    assert first.status_code == 200
    assert first.headers["content-type"] == "image/png"
    assert first.headers["content-disposition"].startswith("inline;")
    assert first.headers["x-content-type-options"] == "nosniff"
    assert first.headers["cache-control"] == "private, no-cache"
    assert first.headers["etag"] == f'"{sha256}-1"'
    # 200 x 100 points at 150 dpi (pdfium rounds to whole pixels).
    width, height = png_size(first.content)
    assert abs(width - 417) <= 1 and abs(height - 208) <= 1
    second_width, second_height = png_size(second.content)
    assert second_height > second_width
    cached = cached_page_path(env.data_dir, sha256, 1)
    assert cached.read_bytes() == first.content

    cached.write_bytes(b"cached")  # served from the cache from now on
    again = await env.http.get(
        f"/api/documents/{document_id}/pages/1.png", headers=env.admin.headers
    )
    assert again.content == b"cached"
    not_modified = await env.http.get(
        f"/api/documents/{document_id}/pages/1.png",
        headers={**env.admin.headers, "If-None-Match": f'"{sha256}-1"'},
    )
    assert not_modified.status_code == 304


async def test_wide_pages_are_at_most_1600_pixels_wide(env: RestEnv) -> None:
    document_id = await add_file(env, pdf_bytes((3000, 400)), "application/pdf")

    response = await env.http.get(
        f"/api/documents/{document_id}/pages/1.png", headers=env.admin.headers
    )

    assert response.status_code == 200
    width, height = png_size(response.content)
    assert width == MAX_WIDTH
    assert 200 <= height <= 220


async def test_page_bounds(env: RestEnv) -> None:
    document_id = await add_file(env, pdf_bytes((100, 100), (100, 100)), "application/pdf")

    beyond = await env.http.get(
        f"/api/documents/{document_id}/pages/3.png", headers=env.admin.headers
    )
    huge = await env.http.get(
        f"/api/documents/{document_id}/pages/99999999999.png", headers=env.admin.headers
    )
    zero = await env.http.get(
        f"/api/documents/{document_id}/pages/0.png", headers=env.admin.headers
    )
    negative = await env.http.get(
        f"/api/documents/{document_id}/pages/-1.png", headers=env.admin.headers
    )
    word = await env.http.get(
        f"/api/documents/{document_id}/pages/one.png", headers=env.admin.headers
    )

    assert (beyond.status_code, beyond.json()) == (404, {"code": "page_not_found"})
    assert beyond.headers["x-content-type-options"] == "nosniff"
    assert (huge.status_code, huge.json()) == (404, {"code": "page_not_found"})
    assert [r.status_code for r in (zero, negative, word)] == [422, 422, 422]
    assert all(r.json()["code"] == "invalid_request" for r in (zero, negative, word))
    assert not (env.data_dir / "pages").exists() or not any(
        (env.data_dir / "pages").rglob("*-3.png")
    )


async def test_page_count_bounds_pages_without_rendering(env: RestEnv) -> None:
    document_id = await add_file(
        env, pdf_bytes((100, 100), (100, 100)), "application/pdf", page_count=1
    )

    response = await env.http.get(
        f"/api/documents/{document_id}/pages/2.png", headers=env.admin.headers
    )

    assert response.status_code == 404
    assert response.json() == {"code": "page_not_found"}


async def test_photo_is_scaled_and_turned_upright(env: RestEnv) -> None:
    rotated = await add_file(env, jpeg_bytes((300, 100), orientation=6), "image/jpeg")
    large = await add_file(env, jpeg_bytes((4000, 1000)), "image/jpeg")

    upright = await env.http.get(f"/api/documents/{rotated}/pages/1.png", headers=env.admin.headers)
    scaled = await env.http.get(f"/api/documents/{large}/pages/1.png", headers=env.admin.headers)
    second = await env.http.get(f"/api/documents/{rotated}/pages/2.png", headers=env.admin.headers)

    assert png_size(upright.content) == (100, 300)
    assert png_size(scaled.content) == (1600, 400)
    assert (second.status_code, second.json()) == (404, {"code": "page_not_found"})


async def test_png_image_page(env: RestEnv) -> None:
    buffer = io.BytesIO()
    Image.new("RGBA", (50, 40), (1, 2, 3, 128)).save(buffer, "PNG")
    document_id = await add_file(env, buffer.getvalue(), "image/png")

    response = await env.http.get(
        f"/api/documents/{document_id}/pages/1.png", headers=env.admin.headers
    )

    assert response.status_code == 200
    assert png_size(response.content) == (50, 40)


@pytest.mark.parametrize(
    ("content", "content_type"), [(XML, "application/xml"), (EML, "message/rfc822")]
)
async def test_xml_and_email_have_no_pages(env: RestEnv, content: bytes, content_type: str) -> None:
    document_id = await add_file(env, content, content_type)

    response = await env.http.get(
        f"/api/documents/{document_id}/pages/1.png", headers=env.admin.headers
    )

    assert response.status_code == 404
    assert response.json() == {"code": "page_not_found"}


async def test_a_corrupt_pdf_has_no_pages(env: RestEnv) -> None:
    document_id = await add_file(env, b"%PDF-1.4 not really", "application/pdf")

    response = await env.http.get(
        f"/api/documents/{document_id}/pages/1.png", headers=env.admin.headers
    )

    assert response.status_code == 404
    assert response.json() == {"code": "page_not_found"}


async def test_pages_follow_the_scope(env: RestEnv) -> None:
    document_id = await add_file(
        env,
        pdf_bytes((100, 100)),
        "application/pdf",
        doc_type=DocType.INVOICE,
        department=Department.ACCOUNTING,
    )

    accounting = await env.http.get(
        f"/api/documents/{document_id}/pages/1.png", headers=env.accounting.headers
    )
    trainee = await env.http.get(
        f"/api/documents/{document_id}/pages/1.png", headers=env.trainee.headers
    )
    malformed = await env.http.get("/api/documents/xyz/pages/1.png", headers=env.admin.headers)

    assert accounting.status_code == 200
    assert (trainee.status_code, trainee.json()) == (404, {"code": "document_not_found"})
    assert (malformed.status_code, malformed.json()) == (404, {"code": "document_not_found"})
