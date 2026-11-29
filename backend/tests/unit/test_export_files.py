"""CSV and XML export of approved invoices: golden files, injection, XSD, determinism.

The golden files in `tests/fixtures/export/` are reviewed snapshots of the formats. After
a deliberate format change, regenerate them with

    UPDATE_EXPORT_GOLDEN=1 pytest tests/unit/test_export_files.py

and review the diff like code.
"""

import copy
import csv
import io
import os
import uuid
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from lxml import etree

from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.export.csv import BOM, COLUMNS, neutralise, render_csv
from digital_mailroom.export.data import (
    ExportedInvoice,
    InvalidInvoiceData,
    approved_data,
    build_export,
)
from digital_mailroom.export.xml import NAMESPACE, export_xml, render_xml, xml_text

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "export"
GOLDEN_CSV = FIXTURES / "invoices.csv"
GOLDEN_XML = FIXTURES / "invoices.xml"
UPDATE_GOLDEN = os.environ.get("UPDATE_EXPORT_GOLDEN") == "1"

# docs/ is outside the backend build context: compose.test.yaml mounts it at /docs; a
# bind-mounted checkout (dev overlay) has it next to backend/.
XSD_CANDIDATES = (
    Path(os.environ.get("EXPORT_XSD", "/docs/export-xml.xsd")),
    Path(__file__).resolve().parents[3] / "docs" / "export-xml.xsd",
)
XSD_PATH = next((path for path in XSD_CANDIDATES if path.is_file()), None)
needs_xsd = pytest.mark.skipif(
    XSD_PATH is None, reason="docs/export-xml.xsd is not mounted (expected at /docs)"
)

DOC_A = uuid.UUID("00000000-0000-4000-8000-00000000000a")
DOC_B = uuid.UUID("00000000-0000-4000-8000-00000000000b")
DOC_C = uuid.UUID("00000000-0000-4000-8000-00000000000c")
RANGE = {"date_from": date(2026, 3, 1), "date_to": date(2026, 3, 31)}

SELLER = {
    "name": "Biuro Serwis Sp. z o.o.",
    "nip": "7792433421",
    "address_line1": "ul. Głogowska 12",
    "address_line2": "60-101 Poznań",
    "country_code": "PL",
}
BUYER = {
    "name": "Centrum Szkoleń Zawodowych Wektra",
    "nip": "5832741092",
    "address_line1": "ul. Wektorowa 12",
    "address_line2": "90-361 Łódź",
    "country_code": "PL",
}


def invoice_data(**changes: Any) -> dict[str, Any]:
    """A valid invoice as stored in `documents.final` (JSON, amounts as strings)."""
    data: dict[str, Any] = {
        "number": "FV/2026/03/0153",
        "issue_date": "2026-03-12",
        "sale_date": "2026-03-10",
        "place_of_issue": "Poznań",
        "currency": "PLN",
        "seller": copy.deepcopy(SELLER),
        "buyer": copy.deepcopy(BUYER),
        "lines": [
            {
                "position": 1,
                "name": 'Papier ksero A4; karton "Premium"',
                "unit": "szt.",
                "quantity": "4",
                "unit_net_price": "112.50",
                "net_value": "450.00",
                "vat_rate": "23",
            },
            {
                "position": 2,
                "name": "Szkolenie BHP \u2013 zwolnione",
                "unit": None,
                "quantity": None,
                "unit_net_price": None,
                "net_value": "1000.00",
                "vat_rate": "zw",
            },
        ],
        "rate_totals": [
            {"rate": "23", "net": "450.00", "vat": "103.50"},
            {"rate": "zw", "net": "1000.00", "vat": "0.00"},
        ],
        "total_net": "1450.00",
        "total_vat": "103.50",
        "total_gross": "1553.50",
        "payment": {
            "due_date": "2026-03-26",
            "form": "6",
            "bank_account": "61109010140000071219812874",
            "paid": False,
            "payment_date": None,
        },
        "exemption_basis": "art. 43 ust. 1 pkt 29 ustawy o VAT",
    }
    data.update(changes)
    return data


def exported(document_id: uuid.UUID, **changes: Any) -> ExportedInvoice:
    return ExportedInvoice(
        document_id=document_id, invoice=Invoice.model_validate(invoice_data(**changes))
    )


def sample_invoices() -> list[ExportedInvoice]:
    """Three invoices, deliberately out of export order: a correction with negative
    amounts and an injection attempt (B), a minimal paid one without optional values (C)."""
    attack = exported(
        DOC_B,
        number="-KOR/1/2026",
        issue_date="2026-03-12",
        sale_date="2026-03-12",
        place_of_issue=None,
        seller={**SELLER, "name": '=HYPERLINK("http://evil.example";"Kliknij")'},
        lines=[
            {
                "position": 1,
                "name": "@SUM(1+1) korekta",
                "unit": "+szt.",
                "quantity": "2.5",
                "unit_net_price": "0.125",
                "net_value": "-12.00",
                "vat_rate": "8",
            }
        ],
        rate_totals=[{"rate": "8", "net": "-12.00", "vat": "-0.96"}],
        total_net="-12.00",
        total_vat="-0.96",
        total_gross="-12.96",
        exemption_basis=None,
    )
    minimal = exported(
        DOC_C,
        number="1/03/2026",
        issue_date="2026-03-02",
        sale_date="2026-03-02",
        place_of_issue=None,
        seller={**SELLER, "address_line2": None},
        lines=[
            {
                "position": 1,
                "name": "Woda mineralna 0 % VAT",
                "net_value": "20.00",
                "vat_rate": "0 KR",
            }
        ],
        rate_totals=[{"rate": "0 KR", "net": "20.00", "vat": "0.00"}],
        total_net="20.00",
        total_vat="0.00",
        total_gross="20.00",
        payment={"paid": True, "payment_date": "2026-03-02", "form": "2"},
        exemption_basis=None,
    )
    return [exported(DOC_A), attack, minimal]


def _golden(path: Path, produced: bytes) -> None:
    if UPDATE_GOLDEN:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(produced)
    assert path.is_file(), f"missing golden file {path}; run with UPDATE_EXPORT_GOLDEN=1"
    assert produced == path.read_bytes(), f"output differs from {path.name}"


def _csv_rows(data: bytes) -> list[list[str]]:
    text = data.decode("utf-8")
    assert text.startswith(BOM)
    return list(csv.reader(io.StringIO(text[len(BOM) :], newline=""), delimiter=";"))


# ----------------------------------------------------------------------------- CSV


def test_csv_matches_the_golden_file() -> None:
    _golden(GOLDEN_CSV, render_csv(sample_invoices()))


def test_csv_encoding_separator_and_line_ends() -> None:
    data = render_csv(sample_invoices())
    assert data.startswith(b"\xef\xbb\xbf")  # UTF-8 byte order mark
    body = data[3:]
    assert body.count(b"\r\n") == body.count(b"\n")  # CRLF only
    header = body.split(b"\r\n", 1)[0].decode()
    assert header == ";".join(COLUMNS)
    assert "Centrum Szkoleń".encode() in body  # UTF-8, not cp1250


def test_csv_has_one_row_per_line_in_export_order() -> None:
    rows = _csv_rows(render_csv(sample_invoices()))
    assert rows[0] == list(COLUMNS)
    body = [dict(zip(COLUMNS, row, strict=True)) for row in rows[1:]]
    # C (2026-03-02) first; then A and B (both 2026-03-12) by number: "'-KOR..." is
    # stored as "-KOR/1/2026", which sorts before "FV/...".
    assert [(r["document_id"], r["line_position"]) for r in body] == [
        (str(DOC_C), "1"),
        (str(DOC_B), "1"),
        (str(DOC_A), "1"),
        (str(DOC_A), "2"),
    ]
    first_a = body[2]
    assert first_a["invoice_total_gross"] == "1553.50"
    assert first_a["line_quantity"] == "4"
    assert first_a["issue_date"] == "2026-03-12"
    assert first_a["payment_form"] == "6"
    assert first_a["paid"] == "false"
    second_a = body[3]
    assert (second_a["line_unit"], second_a["line_quantity"], second_a["line_unit_net_price"]) == (
        "",
        "",
        "",
    )
    assert second_a["line_vat_rate"] == "zw"
    assert body[0]["line_vat_rate"] == "0 KR"
    assert body[0]["paid"] == "true"
    assert body[0]["payment_due_date"] == ""


def test_csv_quotes_separators_and_quotes_inside_fields() -> None:
    rows = _csv_rows(render_csv([exported(DOC_A)]))
    assert rows[1][COLUMNS.index("line_name")] == 'Papier ksero A4; karton "Premium"'
    raw = render_csv([exported(DOC_A)]).decode("utf-8")
    assert '"Papier ksero A4; karton ""Premium"""' in raw


def test_csv_neutralises_formula_injection() -> None:
    rows = _csv_rows(render_csv(sample_invoices()))
    attack = dict(zip(COLUMNS, rows[2], strict=True))
    assert attack["document_id"] == str(DOC_B)
    assert attack["seller_name"] == '\'=HYPERLINK("http://evil.example";"Kliknij")'
    assert attack["line_name"] == "'@SUM(1+1) korekta"
    assert attack["line_unit"] == "'+szt."
    assert attack["invoice_number"] == "'-KOR/1/2026"
    # Numbers stay numbers: a negative amount is not a formula.
    assert attack["line_net_value"] == "-12.00"
    assert attack["invoice_total_gross"] == "-12.96"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("=1+1", "'=1+1"),
        ("+48 600", "'+48 600"),
        ("-2+3", "'-2+3"),
        ("@cmd", "'@cmd"),
        ("\t=1", "'\t=1"),
        ("\r=1", "'\r=1"),
        ("-12.00", "-12.00"),
        ("-7", "-7"),
        ("1234.50", "1234.50"),
        ("Faktura = 1", "Faktura = 1"),
        ("", ""),
        ("-", "'-"),
        ("-1e5", "'-1e5"),
    ],
)
def test_neutralise(value: str, expected: str) -> None:
    assert neutralise(value) == expected


def test_csv_of_no_invoices_is_the_header_only() -> None:
    assert render_csv([]) == (BOM + ";".join(COLUMNS) + "\r\n").encode()


# ----------------------------------------------------------------------------- XML


def test_xml_matches_the_golden_file() -> None:
    _golden(GOLDEN_XML, render_xml(sample_invoices(), **RANGE))


@needs_xsd
def test_xml_is_valid_against_the_documented_schema() -> None:
    assert XSD_PATH is not None
    schema = etree.XMLSchema(etree.parse(str(XSD_PATH)))
    for invoices in (sample_invoices(), []):
        document = etree.fromstring(render_xml(invoices, **RANGE))
        schema.assertValid(document)


@needs_xsd
@pytest.mark.parametrize(
    "mutate",
    [
        lambda root: root.set("version", "2"),
        lambda root: _first(root, "Number").__setattr__("text", " "),
        lambda root: _first(root, "TotalGross").__setattr__("text", "12.5"),
        lambda root: _first(root, "VatRate").__setattr__("text", "7"),
        lambda root: _first(root, "Nip").__setattr__("text", "123"),
        lambda root: _first(root, "Line").set("position", "0"),
        lambda root: root.append(copy.deepcopy(_first(root, "Invoice"))),  # same documentId
    ],
    ids=["version", "blank_text", "money_places", "rate", "nip", "position", "duplicate_document"],
)
def test_the_schema_refuses_what_the_format_excludes(mutate: Callable[[Any], None]) -> None:
    assert XSD_PATH is not None
    schema = etree.XMLSchema(etree.parse(str(XSD_PATH)))
    root = etree.fromstring(render_xml(sample_invoices(), **RANGE))
    mutate(root)
    assert not schema.validate(root)


def _first(root: Any, name: str) -> Any:
    found = root.find(f".//{{{NAMESPACE}}}{name}")
    assert found is not None
    return found


def test_xml_content_and_order() -> None:
    root = etree.fromstring(render_xml(sample_invoices(), **RANGE))
    ns = {"e": NAMESPACE}
    assert root.tag == f"{{{NAMESPACE}}}InvoiceExport"
    assert (root.get("version"), root.get("dateFrom"), root.get("dateTo"), root.get("count")) == (
        "1",
        "2026-03-01",
        "2026-03-31",
        "3",
    )
    assert root.xpath("e:Invoice/@documentId", namespaces=ns) == [
        str(DOC_C),
        str(DOC_B),
        str(DOC_A),
    ]
    a = root.xpath("e:Invoice[@documentId=$id]", namespaces=ns, id=str(DOC_A))[0]
    assert a.findtext("e:Seller/e:AddressLine1", namespaces=ns) == "ul. Głogowska 12"
    assert a.xpath("e:Lines/e:Line/@position", namespaces=ns) == ["1", "2"]
    assert a.findtext("e:Lines/e:Line[2]/e:VatRate", namespaces=ns) == "zw"
    assert a.find("e:Lines/e:Line[2]/e:Quantity", namespaces=ns) is None  # absent: left out
    assert a.findtext("e:TotalGross", namespaces=ns) == "1553.50"
    assert a.findtext("e:Payment/e:Paid", namespaces=ns) == "false"
    c = root.xpath("e:Invoice[@documentId=$id]", namespaces=ns, id=str(DOC_C))[0]
    assert c.find("e:PlaceOfIssue", namespaces=ns) is None
    assert c.find("e:Seller/e:AddressLine2", namespaces=ns) is None
    assert c.findtext("e:Payment/e:PaymentDate", namespaces=ns) == "2026-03-02"
    # XML needs no formula protection: the text is the data as approved.
    b = root.xpath("e:Invoice[@documentId=$id]", namespaces=ns, id=str(DOC_B))[0]
    assert b.findtext("e:Seller/e:Name", namespaces=ns).startswith("=HYPERLINK")


def test_xml_declaration_and_encoding() -> None:
    data = render_xml(sample_invoices(), **RANGE)
    assert data.startswith(b"<?xml version='1.0' encoding='UTF-8'?>\n")
    assert "Łódź".encode() in data


def test_xml_replaces_characters_xml_cannot_hold() -> None:
    assert xml_text("a\x01b\x1fc￾d\te\nf") == "a�b�c�d\te\nf"
    item = exported(DOC_A, place_of_issue="Pozna\x07ń")
    root = etree.fromstring(render_xml([item], **RANGE))
    assert root.findtext(f".//{{{NAMESPACE}}}PlaceOfIssue") == "Pozna�ń"


def test_xml_refuses_an_empty_range() -> None:
    with pytest.raises(ValueError, match="empty date range"):
        render_xml([], date_from=date(2026, 4, 1), date_to=date(2026, 3, 1))


# ----------------------------------------------------------------- determinism, data


def test_both_files_do_not_depend_on_the_input_order() -> None:
    invoices = sample_invoices()
    reordered = [invoices[2], invoices[0], invoices[1]]
    assert render_csv(invoices) == render_csv(reordered)
    assert render_xml(invoices, **RANGE) == render_xml(reordered, **RANGE)


def test_build_export_keeps_the_range_and_feeds_both_formats() -> None:
    outside = exported(uuid.uuid4(), issue_date="2026-04-01", sale_date="2026-04-01")
    export = build_export([*sample_invoices(), outside], **RANGE)
    assert [item.document_id for item in export.invoices] == [DOC_C, DOC_B, DOC_A]
    assert export_xml(export) == render_xml(sample_invoices(), **RANGE)


def test_approved_data_prefers_final_over_extracted() -> None:
    final = invoice_data(number="FINAL/1")
    extracted = invoice_data(number="EXTRACTED/1")
    assert approved_data(final, extracted).number == "FINAL/1"
    assert approved_data(None, extracted).number == "EXTRACTED/1"


@pytest.mark.parametrize(
    ("final", "extracted"),
    [(None, None), ({"number": "x"}, None), (None, {**invoice_data(), "total_net": 1.5})],
)
def test_approved_data_refuses_what_is_not_an_invoice(
    final: dict[str, Any] | None, extracted: dict[str, Any] | None
) -> None:
    with pytest.raises(InvalidInvoiceData):
        approved_data(final, extracted)
