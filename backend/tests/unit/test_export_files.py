"""CSV and XML export of approved invoices: golden files, injection, XSD, determinism.

The golden files in `tests/fixtures/export/` are reviewed snapshots of the formats. After
a deliberate format change, regenerate them with

    UPDATE_EXPORT_GOLDEN=1 pytest tests/unit/test_export_files.py

and review the diff like code.
"""

import copy
import csv
import dataclasses
import io
import os
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from lxml import etree
from structlog.testing import capture_logs

from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.export.csv import COLUMNS, neutralise, render_csv
from digital_mailroom.export.data import (
    ExportedInvoice,
    InvalidInvoiceData,
    InvoiceExport,
    approved_data,
    build_export,
    rfc3339,
)
from digital_mailroom.export.xml import (
    NAMESPACE,
    export_xml,
    render_xml,
    schema_checked,
    schema_problem,
    xml_text,
)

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


def exported(
    document_id: uuid.UUID,
    *,
    received_at: datetime = datetime(2026, 3, 16, 9, tzinfo=UTC),
    approved_by: str | None = None,
    **changes: Any,
) -> ExportedInvoice:
    return ExportedInvoice(
        document_id=document_id,
        invoice=Invoice.model_validate(invoice_data(**changes)),
        received_date=received_at.date(),
        received_at=received_at,
        approved_at=received_at,
        approved_by=approved_by,
    )


def sample_invoices() -> list[ExportedInvoice]:
    """Three invoices, deliberately out of export order: a correction with negative
    amounts and an injection attempt (B), a minimal paid one without optional values (C)."""
    attack = exported(
        DOC_B,
        received_at=datetime(2026, 3, 16, 8, tzinfo=UTC),
        approved_by="accounting@wektra.example",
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
        received_at=datetime(2026, 3, 31, 10, tzinfo=UTC),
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
    return list(csv.reader(io.StringIO(data.decode("utf-8"), newline="")))


# ----------------------------------------------------------------------------- CSV


def test_csv_matches_the_golden_file() -> None:
    _golden(GOLDEN_CSV, render_csv(sample_invoices()))


def test_csv_encoding_separator_and_line_ends() -> None:
    data = render_csv(sample_invoices())
    assert not data.startswith(b"\xef\xbb\xbf")
    assert data.count(b"\r\n") == data.count(b"\n")
    assert data.split(b"\r\n", 1)[0].decode() == ",".join(COLUMNS)
    assert b"Biuro Serwis Sp. z o.o." in data


def test_csv_has_one_row_per_invoice_in_receipt_order() -> None:
    rows = _csv_rows(render_csv(sample_invoices()))
    assert rows[0] == list(COLUMNS)
    body = [dict(zip(COLUMNS, row, strict=True)) for row in rows[1:]]
    assert [r["document_id"] for r in body] == [str(DOC_B), str(DOC_A), str(DOC_C)]
    b, a, c = body
    assert b["approved_by"] == "accounting@wektra.example"
    assert (b["net_8"], b["vat_8"]) == ("-12.00", "-0.96")
    assert a["approved_by"] == ""
    assert a["approved_at"] == "2026-03-16T09:00:00.000Z"
    assert a["received_date"] == "2026-03-16"
    assert a["issue_date"] == "2026-03-12"
    assert (a["net_23"], a["vat_23"], a["net_zw"]) == ("450.00", "103.50", "1000.00")
    assert (a["net_8"], a["vat_8"], a["net_5"], a["vat_5"]) == ("", "", "", "")
    assert a["total_gross"] == "1553.50"
    assert a["payment_form"] == "6"
    assert a["paid"] == "false"
    assert c["received_date"] == "2026-03-31"
    assert c["net_0"] == "20.00"
    assert c["paid"] == "true"
    assert c["due_date"] == ""


def test_csv_sums_all_rows_for_the_same_vat_rate() -> None:
    item = exported(
        DOC_A,
        rate_totals=[
            {"rate": "23", "net": "300.00", "vat": "69.00"},
            {"rate": "23", "net": "150.00", "vat": "34.50"},
        ],
    )
    row = dict(zip(COLUMNS, _csv_rows(render_csv([item]))[1], strict=True))
    assert (row["net_23"], row["vat_23"]) == ("450.00", "103.50")


def test_csv_quotes_separators_and_quotes_inside_fields() -> None:
    name = 'Spółka, "Premium"'
    item = exported(DOC_A, seller={**SELLER, "name": name})
    data = render_csv([item])
    assert _csv_rows(data)[1][COLUMNS.index("seller_name")] == name
    assert '"Spółka, ""Premium"""' in data.decode()


def test_csv_neutralises_formula_injection() -> None:
    rows = _csv_rows(render_csv(sample_invoices()))
    attack = dict(zip(COLUMNS, rows[1], strict=True))
    assert attack["document_id"] == str(DOC_B)
    assert attack["seller_name"] == '\'=HYPERLINK("http://evil.example";"Kliknij")'
    assert attack["number"] == "'-KOR/1/2026"
    assert attack["total_net"] == "-12.00"
    assert attack["total_gross"] == "-12.96"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("=1+1", "'=1+1"),
        ("+48 600", "'+48 600"),
        ("-2+3", "'-2+3"),
        ("@cmd", "'@cmd"),
        ("\t=1", "'\t=1"),
        ("\r=1", "'\r=1"),
        ("-12.00", "'-12.00"),
        ("-7", "'-7"),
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
    assert render_csv([]) == (",".join(COLUMNS) + "\r\n").encode()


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
        lambda root: root.attrib.pop("from"),
        lambda root: _first(root, "number").__setattr__("text", " "),
        lambda root: _first(root, "total_gross").__setattr__("text", "12.5"),
        lambda root: _first(root, "vat_rate").__setattr__("text", "7"),
        lambda root: _first(root, "nip").__setattr__("text", "123"),
        lambda root: _first(root, "position").__setattr__("text", "0"),
        lambda root: root.append(copy.deepcopy(_first(root, "invoice"))),
    ],
    ids=["from", "blank_text", "money_places", "rate", "nip", "position", "duplicate_document"],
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
    assert root.tag == f"{{{NAMESPACE}}}invoices"
    assert (root.get("from"), root.get("to")) == ("2026-03-01", "2026-03-31")
    assert root.xpath("e:invoice/@document-id", namespaces=ns) == [
        str(DOC_B),
        str(DOC_A),
        str(DOC_C),
    ]
    a = root.xpath("e:invoice[@document-id=$id]", namespaces=ns, id=str(DOC_A))[0]
    assert a.get("received-date") == "2026-03-16"
    assert a.get("approved-at") == "2026-03-16T09:00:00.000Z"
    assert a.get("approved-by") is None
    assert a.findtext("e:seller/e:address_line1", namespaces=ns) == "ul. Głogowska 12"
    assert a.xpath("e:lines/e:line/e:position/text()", namespaces=ns) == ["1", "2"]
    assert a.findtext("e:lines/e:line[2]/e:vat_rate", namespaces=ns) == "zw"
    assert a.find("e:lines/e:line[2]/e:quantity", namespaces=ns) is None
    assert a.findtext("e:total_gross", namespaces=ns) == "1553.50"
    assert a.findtext("e:payment/e:paid", namespaces=ns) == "false"
    c = root.xpath("e:invoice[@document-id=$id]", namespaces=ns, id=str(DOC_C))[0]
    assert c.find("e:place_of_issue", namespaces=ns) is None
    assert c.find("e:seller/e:address_line2", namespaces=ns) is None
    assert c.findtext("e:payment/e:payment_date", namespaces=ns) == "2026-03-02"
    b = root.xpath("e:invoice[@document-id=$id]", namespaces=ns, id=str(DOC_B))[0]
    assert b.get("approved-by") == "accounting@wektra.example"
    assert b.findtext("e:seller/e:name", namespaces=ns).startswith("=HYPERLINK")


def test_xml_declaration_and_encoding() -> None:
    data = render_xml(sample_invoices(), **RANGE)
    assert data.startswith(b"<?xml version='1.0' encoding='UTF-8'?>\n")
    assert "Łódź".encode() in data


def test_xml_replaces_characters_xml_cannot_hold() -> None:
    assert xml_text("a\x01b\x1fc￾d\te\nf") == "a�b�c�d\te\nf"
    item = exported(DOC_A, place_of_issue="Pozna\x07ń")
    root = etree.fromstring(render_xml([item], **RANGE))
    assert root.findtext(f".//{{{NAMESPACE}}}place_of_issue") == "Pozna�ń"


def test_xml_refuses_an_empty_range() -> None:
    with pytest.raises(ValueError, match="empty date range"):
        render_xml([], date_from=date(2026, 4, 1), date_to=date(2026, 3, 1))


def _repeated_positions(document_id: uuid.UUID) -> ExportedInvoice:
    """An invoice `Invoice` accepts but the schema refuses: line positions 1, 1."""
    lines = invoice_data()["lines"]
    lines[1]["position"] = 1
    return exported(document_id, lines=lines)


def test_schema_problem_names_repeated_line_positions() -> None:
    assert schema_problem(exported(DOC_A).invoice) is None
    assert schema_problem(_repeated_positions(DOC_A).invoice) == "repeated line positions: 1"


@needs_xsd
def test_an_invoice_that_would_break_the_schema_is_left_out_and_logged() -> None:
    assert XSD_PATH is not None
    schema = etree.XMLSchema(etree.parse(str(XSD_PATH)))
    broken = _repeated_positions(uuid.UUID("00000000-0000-4000-8000-0000000000dd"))
    # Skipped earlier, by `load_approved_invoices` (its data is not an invoice).
    not_an_invoice = uuid.UUID("00000000-0000-4000-8000-0000000000ee")
    invoices = [*sample_invoices(), broken]

    with capture_logs() as logs:
        root = etree.fromstring(render_xml(invoices, **RANGE))
    schema.assertValid(root)
    assert root.xpath("e:invoice/@document-id", namespaces={"e": NAMESPACE}) == [
        str(DOC_B),
        str(DOC_A),
        str(DOC_C),
    ]

    export = InvoiceExport(
        date_from=RANGE["date_from"],
        date_to=RANGE["date_to"],
        invoices=tuple(invoices),
        skipped=(not_an_invoice,),
    )
    with capture_logs() as more_logs:
        checked = schema_checked(export)
    assert checked.skipped == (not_an_invoice, broken.document_id)
    assert [item.document_id for item in checked.invoices] == [DOC_A, DOC_B, DOC_C]
    assert export_xml(export) == render_xml(sample_invoices(), **RANGE)
    for captured in (logs, more_logs):
        assert {
            "event": "export_invoice_skipped",
            "document_id": str(broken.document_id),
            "format": "xml",
            "reason": "repeated line positions: 1",
            "log_level": "warning",
        } in captured


@needs_xsd
def test_the_xsd_does_refuse_repeated_line_positions() -> None:
    # The reason the exporter leaves such an invoice out (UniqueLinePosition).
    assert XSD_PATH is not None
    schema = etree.XMLSchema(etree.parse(str(XSD_PATH)))
    root = etree.fromstring(render_xml([exported(DOC_A)], **RANGE))
    positions = root.findall(f".//{{{NAMESPACE}}}position")
    positions[1].text = positions[0].text
    assert not schema.validate(root)


def test_a_document_twice_in_the_input_is_written_once() -> None:
    root = etree.fromstring(render_xml([exported(DOC_A), exported(DOC_A)], **RANGE))
    assert root.xpath("e:invoice/@document-id", namespaces={"e": NAMESPACE}) == [str(DOC_A)]


@needs_xsd
def test_the_exporter_knows_every_identity_constraint_of_the_schema() -> None:
    # A new xs:unique or xs:key in the XSD needs a matching check in `export.xml`
    # (`schema_problem` or the document check); this test points at it.
    assert XSD_PATH is not None
    xs = {"xs": "http://www.w3.org/2001/XMLSchema"}
    tree = etree.parse(str(XSD_PATH))
    names = {
        node.get("name")
        for node in tree.xpath("//xs:unique | //xs:key | //xs:keyref", namespaces=xs)
    }
    assert names == {"UniqueDocument", "UniqueLinePosition"}


def test_every_export_uses_one_timestamp_format() -> None:
    moment = datetime(2026, 3, 16, 10, 0, 0, 123456, tzinfo=timezone(timedelta(hours=1)))
    item = dataclasses.replace(exported(DOC_A), approved_at=moment)
    expected = "2026-03-16T09:00:00.123Z"
    assert rfc3339(moment) == expected
    row = dict(zip(COLUMNS, _csv_rows(render_csv([item]))[1], strict=True))
    assert row["approved_at"] == expected
    root = etree.fromstring(render_xml([item], **RANGE))
    assert root.find(f"{{{NAMESPACE}}}invoice").get("approved-at") == expected
    with pytest.raises(ValueError, match="time-zone aware"):
        rfc3339(datetime(2026, 3, 16, 9))


# ----------------------------------------------------------------- determinism, data


def test_both_files_do_not_depend_on_the_input_order() -> None:
    invoices = sample_invoices()
    reordered = [invoices[2], invoices[0], invoices[1]]
    assert render_csv(invoices) == render_csv(reordered)
    assert render_xml(invoices, **RANGE) == render_xml(reordered, **RANGE)


def test_build_export_keeps_the_range_and_feeds_both_formats() -> None:
    outside = exported(uuid.uuid4(), received_at=datetime(2026, 4, 1, tzinfo=UTC))
    export = build_export([*sample_invoices(), outside], **RANGE)
    assert [item.document_id for item in export.invoices] == [DOC_B, DOC_A, DOC_C]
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
