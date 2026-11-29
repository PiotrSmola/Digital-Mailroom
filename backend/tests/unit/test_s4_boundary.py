"""API boundary conventions: camelCase, error bodies, the ErrorCode registry, file headers."""

import os
import re
import uuid
from enum import StrEnum
from pathlib import Path

import pytest
from pydantic import ValidationError
from starlette.requests import Request

from digital_mailroom.api.errors import ApiError, ErrorCode, error_body, field_errors, field_path
from digital_mailroom.api.files import (
    XML_CONTENT_SECURITY_POLICY,
    content_disposition,
    disposition_for,
    etag_matches,
    file_headers,
)
from digital_mailroom.api.schemas import CamelModel, camel_keys, camel_path, to_camel
from digital_mailroom.domain.status import DocumentStatus

# --------------------------------------------------------------------- the contract

_CANDIDATES = [
    Path(os.environ.get("CONTRACT_DIR", "/contract")),
    Path(__file__).resolve().parents[3] / "docs" / "api",
]
CONTRACT_DIR = next((path for path in _CANDIDATES if (path / "openapi.yaml").is_file()), None)


def _openapi_enum(schema: str) -> list[str]:
    """The `enum` list of a schema under `components.schemas` (block form, `- value`)."""
    assert CONTRACT_DIR is not None
    text = (CONTRACT_DIR / "openapi.yaml").read_text(encoding="utf-8")
    block = re.search(rf"^    {schema}:\n(.*?)(?=^    \S)", text, re.MULTILINE | re.DOTALL)
    assert block, f"{schema} not found in openapi.yaml"
    enum = re.search(r"^      enum:\n((?:\s+(?:- \S+|#.*)\n)+)", block.group(1), re.MULTILINE)
    assert enum, f"{schema} has no block enum"
    return re.findall(r"- (\S+)", enum.group(1))


@pytest.mark.skipif(CONTRACT_DIR is None, reason="docs/api is not mounted")
def test_the_error_code_registry_equals_the_contract() -> None:
    assert [code.value for code in ErrorCode] == _openapi_enum("ErrorCode")


# ---------------------------------------------------------------------- camelCase


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("net_value", "netValue"),
        ("retry_after", "retryAfter"),
        ("rate_totals", "rateTotals"),
        ("address_line1", "addressLine1"),
        ("status", "status"),
        ("alreadyCamel", "alreadyCamel"),
        ("_private", "_private"),
    ],
)
def test_to_camel(name: str, expected: str) -> None:
    assert to_camel(name) == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("lines[0].net_value", "lines[0].netValue"),
        ("payment.bank_account", "payment.bankAccount"),
        ("rate_totals[1].vat", "rateTotals[1].vat"),
        ("rate_totals[1]", "rateTotals[1]"),
        ("number", "number"),
        ("seller.address_line1", "seller.addressLine1"),
    ],
)
def test_camel_path_converts_each_name_segment(path: str, expected: str) -> None:
    assert camel_path(path) == expected


def test_camel_keys_converts_nested_dicts_and_lists_but_not_values() -> None:
    data = {"total_net": "1.00", "lines": [{"net_value": "1.00", "vat_rate": "23"}]}

    assert camel_keys(data) == {
        "totalNet": "1.00",
        "lines": [{"netValue": "1.00", "vatRate": "23"}],
    }


class _Result(CamelModel):
    resumed_stage: str | None
    status: DocumentStatus


def test_camel_model_dumps_camel_case_and_builds_by_attribute_name() -> None:
    result = _Result(resumed_stage="extract", status=DocumentStatus.CLASSIFIED)

    assert result.model_dump(mode="json") == {"resumedStage": "extract", "status": "CLASSIFIED"}
    assert result.model_dump_json() == '{"resumedStage":"extract","status":"CLASSIFIED"}'


def test_camel_model_reads_camel_case_and_refuses_unknown_members() -> None:
    parsed = _Result.model_validate({"resumedStage": None, "status": "FAILED"})
    assert parsed.resumed_stage is None

    with pytest.raises(ValidationError) as caught:
        _Result.model_validate({"resumedStage": None, "status": "FAILED", "other": 1})
    assert caught.value.errors()[0]["type"] == "extra_forbidden"


# --------------------------------------------------------------------- error bodies


def test_error_body_is_only_the_code_without_details() -> None:
    assert error_body(ErrorCode.NOT_AUTHENTICATED) == {"code": "not_authenticated"}


def test_error_details_are_camel_case_with_enums_by_value() -> None:
    error = ApiError(
        409,
        ErrorCode.DOCUMENT_VERSION_CONFLICT,
        status=DocumentStatus.NEEDS_REVIEW,
        version=4,
    )
    assert error.body() == {
        "code": "document_version_conflict",
        "details": {"status": "NEEDS_REVIEW", "version": 4},
    }
    assert ApiError(429, "too_many_requests", retry_after=60).body() == {
        "code": "too_many_requests",
        "details": {"retryAfter": 60},
    }


def test_duplicate_document_carries_its_id_at_the_top_level() -> None:
    document_id = uuid.uuid4()

    body = ApiError(409, ErrorCode.DUPLICATE_DOCUMENT, extra={"id": document_id}).body()

    assert body == {"code": "duplicate_document", "id": str(document_id)}


def test_an_unknown_code_cannot_be_raised() -> None:
    with pytest.raises(ValueError, match="not a valid ErrorCode"):
        ApiError(400, "something_new")


def test_every_code_is_lower_snake_case() -> None:
    for code in ErrorCode:
        assert re.fullmatch(r"[a-z]+(_[a-z]+)*", code.value), code
        assert isinstance(code, StrEnum)


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        (("body", "data", "lines", 0, "net_value"), "data.lines[0].netValue"),
        (("body", "password"), "password"),
        (("query", "first"), "first"),
        (("path", "id"), "id"),
        (("body",), ""),
        (("lines", 1, "quantity"), "lines[1].quantity"),
        (("body", "note", "function-after[_collapse(), str]"), "note"),
    ],
)
def test_field_path_drops_the_location_and_converts_names(
    location: tuple[int | str, ...], expected: str
) -> None:
    assert field_path(location) == expected


def test_field_errors_keep_path_and_type_only_and_never_echo_the_input() -> None:
    errors = field_errors(
        [
            {"loc": ("body", "password"), "type": "string_too_short", "input": "secret"},
            {"loc": ("body", "password"), "type": "string_too_short", "input": "secret"},
            {"loc": ("body", "extra_thing"), "type": "extra_forbidden", "input": 1},
        ]
    )

    assert errors == [
        {"path": "password", "type": "string_too_short"},
        {"path": "extraThing", "type": "extra_forbidden"},
    ]


# --------------------------------------------------------------------- file headers


@pytest.mark.parametrize(
    ("content_type", "download", "expected"),
    [
        ("application/pdf", False, "inline"),
        ("image/jpeg", False, "inline"),
        ("image/png", False, "inline"),
        ("application/pdf", True, "attachment"),
        ("application/xml", False, "attachment"),
        ("message/rfc822", False, "attachment"),
        ("text/html", False, "attachment"),
        ("Application/XML; charset=utf-8", False, "attachment"),
    ],
)
def test_xml_and_email_are_always_attachments(
    content_type: str, download: bool, expected: str
) -> None:
    assert disposition_for(content_type, download=download) == expected


def test_xml_gets_nosniff_a_sandbox_and_revalidated_caching() -> None:
    headers = file_headers(
        content_type="application/xml",
        filename="faktura.xml",
        etag="ab" * 32,
        disposition="attachment",
    )

    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Content-Security-Policy"] == XML_CONTENT_SECURITY_POLICY
    assert headers["Cache-Control"] == "private, no-cache"
    assert headers["ETag"] == f'"{"ab" * 32}"'
    assert headers["Content-Disposition"].startswith("attachment;")


def test_a_pdf_gets_nosniff_but_no_sandbox() -> None:
    headers = file_headers(
        content_type="application/pdf", filename="a.pdf", etag="x", disposition="inline"
    )

    assert headers["X-Content-Type-Options"] == "nosniff"
    assert "Content-Security-Policy" not in headers


@pytest.mark.parametrize(
    ("filename", "ascii_name", "encoded"),
    [
        ("Faktura 1.pdf", "Faktura 1.pdf", "Faktura%201.pdf"),
        ("Żółć łódź.pdf", "Zoc odz.pdf", "%C5%BB%C3%B3%C5%82%C4%87%20%C5%82%C3%B3d%C5%BA.pdf"),
        ('a"b\r\nc/..\\d.xml', "abc..d.xml", "abc..d.xml"),
        ("\x00\x01", "document", "document"),
    ],
)
def test_content_disposition_is_safe_and_keeps_unicode_names(
    filename: str, ascii_name: str, encoded: str
) -> None:
    value = content_disposition("inline", filename)

    assert value == f"inline; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"
    assert "\r" not in value and "\n" not in value


def _request(if_none_match: str | None) -> Request:
    headers = [(b"if-none-match", if_none_match.encode())] if if_none_match else []
    return Request({"type": "http", "method": "GET", "path": "/", "headers": headers})


@pytest.mark.parametrize(
    ("header", "matches"),
    [
        (None, False),
        ('"abc"', True),
        ('W/"abc"', True),
        ('"other", "abc"', True),
        ("*", True),
        ('"abcd"', False),
        ("abc", False),
    ],
)
def test_if_none_match(header: str | None, matches: bool) -> None:
    assert etag_matches(_request(header), "abc") is matches
