"""The review logic without a database: available actions, corrected data, final field
states, the serializers, error codes, UTF-16 sniffing and the page renderer's bounds."""

import io
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from digital_mailroom.api.auth import CurrentUser
from digital_mailroom.api.errors import ErrorCode
from digital_mailroom.db.models import Department, Document, UserRole
from digital_mailroom.domain.document import DocType, FieldState
from digital_mailroom.domain.organization import ORGANIZATION_NIP
from digital_mailroom.domain.status import DocumentStatus, Stage
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.intake.filetypes import XML, detect_file_type
from digital_mailroom.pipeline.contracts import FIELD_STATE, Finding
from digital_mailroom.review.actions import STUCK_AFTER, available_actions, is_stuck
from digital_mailroom.review.codes import DocumentAction
from digital_mailroom.review.data import corrected_fields, parse_invoice_input
from digital_mailroom.review.errors import ALL_REVIEW_ERRORS, InvalidDocumentData
from digital_mailroom.review.findings import final_findings, result_view
from digital_mailroom.review.previews import MAX_WIDTH, render_page

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
A = DocumentAction

ADMIN = CurrentUser(uuid.uuid4(), "a@x", "Admin", UserRole.ADMIN, None)
ACCOUNTING = CurrentUser(uuid.uuid4(), "b@x", "Acc", UserRole.REVIEWER, "accounting")
TRAINEE = CurrentUser(uuid.uuid4(), "c@x", "Tr", UserRole.REVIEWER, "trainee_office")

INVOICE: dict[str, Any] = {
    "number": "FV/1/2026",
    "issueDate": "2026-11-20",
    "saleDate": "2026-11-20",
    "seller": {"name": "Dostawca", "nip": "5260250274", "addressLine1": "ul. Prosta 1"},
    "buyer": {"name": "Wektra", "nip": ORGANIZATION_NIP, "addressLine1": "ul. Wektorowa 12"},
    "lines": [{"position": 1, "name": "Kurs", "netValue": "100.00", "vatRate": "23"}],
    "rateTotals": [{"rate": "23", "net": "100.00", "vat": "23.00"}],
    "totalNet": "100.00",
    "totalVat": "23.00",
    "totalGross": "123.00",
    "payment": {},
}


def document(
    status: DocumentStatus,
    *,
    doc_type: DocType | None = DocType.INVOICE,
    department: Department | None = Department.ACCOUNTING,
    extracted: dict[str, Any] | None = None,
    updated_minutes_ago: float = 0,
    uploaded_by: uuid.UUID | None = None,
) -> Document:
    return Document(
        id=uuid.uuid4(),
        status=status,
        doc_type=doc_type,
        department=department,
        extracted=extracted,
        updated_at=NOW - timedelta(minutes=updated_minutes_ago),
        uploaded_by=uploaded_by,
    )


# ------------------------------------------------------------------ available actions


@pytest.mark.parametrize(
    ("doc", "expected"),
    [
        (
            document(DocumentStatus.NEEDS_REVIEW, doc_type=DocType.UNKNOWN, department=None),
            [A.REJECT, A.RECLASSIFY],
        ),
        (
            document(DocumentStatus.NEEDS_REVIEW, extracted={"number": "1"}),
            [A.APPROVE, A.APPROVE_WITH_CORRECTIONS, A.REJECT, A.RECLASSIFY],
        ),
        (
            document(DocumentStatus.NEEDS_REVIEW, extracted=None),
            [A.APPROVE_WITH_CORRECTIONS, A.REJECT, A.RECLASSIFY],
        ),
        (
            document(
                DocumentStatus.NEEDS_REVIEW,
                doc_type=DocType.TRAINEE_REQUEST,
                department=Department.TRAINEE_OFFICE,
            ),
            [A.APPROVE, A.REJECT, A.RECLASSIFY],
        ),
        (document(DocumentStatus.FAILED), [A.REJECT, A.RETRY]),
        (document(DocumentStatus.RECEIVED, updated_minutes_ago=16), [A.RETRY]),
        (document(DocumentStatus.EXTRACTED, updated_minutes_ago=15.5), [A.RETRY]),
        (document(DocumentStatus.CLASSIFIED, updated_minutes_ago=14), []),
        (document(DocumentStatus.APPROVED, updated_minutes_ago=60), []),
        (document(DocumentStatus.REJECTED), []),
        (document(DocumentStatus.EXPORTED), []),
    ],
)
def test_available_actions_for_an_admin(doc: Document, expected: list[DocumentAction]) -> None:
    assert available_actions(doc, ADMIN, now=NOW) == expected


def test_available_actions_follow_the_scope_and_the_role() -> None:
    stuck = document(DocumentStatus.TEXT_READY, updated_minutes_ago=30)
    failed = document(DocumentStatus.FAILED)
    own = document(
        DocumentStatus.NEEDS_REVIEW,
        doc_type=DocType.UNKNOWN,
        department=None,
        uploaded_by=TRAINEE.id,
    )

    assert available_actions(stuck, ACCOUNTING, now=NOW) == []  # admins only
    assert available_actions(failed, ACCOUNTING, now=NOW) == [A.REJECT, A.RETRY]
    assert available_actions(failed, TRAINEE, now=NOW) == []  # outside the scope
    assert available_actions(own, TRAINEE, now=NOW) == [A.REJECT, A.RECLASSIFY]
    assert available_actions(own, ACCOUNTING, now=NOW) == []


def test_stuck_threshold() -> None:
    assert timedelta(minutes=15) == STUCK_AFTER
    assert not is_stuck(document(DocumentStatus.RECEIVED, updated_minutes_ago=15), now=NOW)
    assert is_stuck(document(DocumentStatus.RECEIVED, updated_minutes_ago=15.01), now=NOW)
    assert not is_stuck(document(DocumentStatus.FAILED, updated_minutes_ago=60), now=NOW)


# ----------------------------------------------------------------------- data


def test_parse_invoice_input_converts_camel_case() -> None:
    parsed = parse_invoice_input(INVOICE)

    assert parsed.seller.address_line1 == "ul. Prosta 1"
    assert str(parsed.lines[0].net_value) == "100.00"
    assert parsed.payment.paid is False


def test_parse_invoice_input_refuses_snake_case_and_unknown_keys() -> None:
    data = {**INVOICE, "total_gross": "123.00", "colour": "red"}
    del data["totalGross"]

    with pytest.raises(InvalidDocumentData) as raised:
        parse_invoice_input(data)

    assert raised.value.errors == [{"loc": ("total_gross",), "type": "extra_forbidden"}]
    with pytest.raises(InvalidDocumentData) as unknown:
        parse_invoice_input({**INVOICE, "colour": "red"})
    assert unknown.value.errors == [{"loc": ("colour",), "type": "extra_forbidden"}]


def test_parse_invoice_input_reports_model_errors_without_input() -> None:
    data = {**INVOICE, "lines": [{**INVOICE["lines"][0], "vatRate": "7"}], "totalNet": 1.5}

    with pytest.raises(InvalidDocumentData) as raised:
        parse_invoice_input(data)

    assert {(error["loc"], error["type"]) for error in raised.value.errors} >= {
        (("lines", 0, "vat_rate"), "enum"),
        (("total_net",), "value_error"),
    }
    assert all(set(error) == {"loc", "type"} for error in raised.value.errors)


def test_corrected_fields() -> None:
    extracted = {"number": "1", "lines": [{"name": "a", "unit": None}], "payment": {"paid": False}}
    final = {"number": "2", "lines": [{"name": "a", "unit": "szt."}], "payment": {}}

    assert corrected_fields(extracted, final) == ["number", "lines[0].unit", "payment.paid"]
    assert corrected_fields(None, {"number": "1"}) == ["number"]
    assert corrected_fields(extracted, None) == []
    assert corrected_fields(extracted, extracted) == []


# -------------------------------------------------------------------- findings


def test_final_findings_and_views() -> None:
    invoice = Invoice.model_validate(
        parse_invoice_input({**INVOICE, "totalGross": "124.00"}).model_dump()
    )
    rules, states = final_findings(invoice, reference_date=date(2026, 11, 25), duplicates=())

    [failed] = [finding for finding in rules if not finding.passed]
    assert (failed.code, failed.kind, failed.field) == ("totals", "gross_mismatch", "total_gross")
    assert {state.field_state for state in states} == {FieldState.CONFIRMED, FieldState.RULE_FAILED}
    [bad] = [state for state in states if state.field_state is FieldState.RULE_FAILED]
    assert (bad.field, bad.params) == ("total_gross", {"basis": "rule", "rule": "totals"})

    view = result_view((finding, Stage.VALIDATE) for finding in [*rules, *states])
    assert [f.code for f in view.findings] == [f.code for f in rules]
    entry = next(state for state in view.field_states if state.path == "totalGross")
    assert (entry.state, entry.basis, entry.rule, entry.start, entry.end) == (
        FieldState.RULE_FAILED,
        "rule",
        "totals",
        None,
        None,
    )
    assert [finding.field for finding in entry.findings] == ["totalGross"]
    confirmed = next(state for state in view.field_states if state.path == "seller.addressLine1")
    assert (confirmed.basis, confirmed.findings) == (None, ())


def test_field_state_view_reads_grounding_evidence_from_params() -> None:
    row = Finding(
        code=FIELD_STATE,
        passed=True,
        field="lines[0].net_value",
        field_state=FieldState.CONFIRMED,
        params={"basis": "source_text", "start": 10, "end": 16},
    )

    [entry] = result_view([(row, Stage.VALIDATE)]).field_states

    assert (entry.path, entry.basis, entry.start, entry.end, entry.rule) == (
        "lines[0].netValue",
        "source_text",
        10,
        16,
        None,
    )


def test_review_error_codes_are_api_error_codes() -> None:
    codes = {error.code for error in ALL_REVIEW_ERRORS}
    assert codes <= {code.value for code in ErrorCode}
    assert all(error.http_status in {403, 404, 409, 422} for error in ALL_REVIEW_ERRORS)


# ----------------------------------------------------------------- file types


@pytest.mark.parametrize(
    ("bom", "encoding"), [(b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")]
)
def test_utf16_xml_is_detected(bom: bytes, encoding: str) -> None:
    declared = bom + '<?xml version="1.0" encoding="UTF-16"?><Faktura/>'.encode(encoding)
    bare = bom + "<Faktura/>".encode(encoding)

    assert detect_file_type(declared) is XML
    assert detect_file_type(declared[:13]) is XML  # a head cut in the middle of a character
    assert detect_file_type(bare, filename="f.xml") is XML
    assert detect_file_type(bare, filename="f.bin") is None
    assert detect_file_type(bom + "hello".encode(encoding)) is None


# ------------------------------------------------------------------ renderer


def _save(tmp_path: Path, image: Image.Image, fmt: str, **options: Any) -> Path:
    path = tmp_path / f"file.{fmt.lower()}"
    image.save(path, fmt, **options)
    return path


def test_render_pdf_bounds(tmp_path: Path) -> None:
    pages = [Image.new("RGB", (100, 100)), Image.new("RGB", (5000, 50))]
    path = tmp_path / "doc.pdf"
    pages[0].save(path, "PDF", save_all=True, append_images=pages[1:], resolution=72.0)

    first = render_page(str(path), "application/pdf", 1)
    wide = render_page(str(path), "application/pdf", 2)
    beyond = render_page(str(path), "application/pdf", 3)

    assert first.page_count == 2 and first.png is not None
    assert wide.png is not None
    with Image.open(io.BytesIO(wide.png)) as image:
        assert image.width <= MAX_WIDTH
    assert (beyond.page_count, beyond.png, beyond.problem) == (2, None, None)


def test_render_refuses_broken_files(tmp_path: Path) -> None:
    broken_pdf = tmp_path / "broken.pdf"
    broken_pdf.write_bytes(b"%PDF-1.4 nothing")
    broken_png = tmp_path / "broken.png"
    broken_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 20)

    pdf = render_page(str(broken_pdf), "application/pdf", 1)
    png = render_page(str(broken_png), "image/png", 1)

    assert pdf.png is None and pdf.problem
    assert png.png is None and png.problem


def test_render_refuses_decompression_bombs(tmp_path: Path) -> None:
    path = _save(tmp_path, Image.new("1", (12000, 12000)), "PNG")

    rendered = render_page(str(path), "image/png", 1)

    assert rendered.png is None
    assert rendered.problem
