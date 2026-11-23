from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from lxml import etree

from digital_mailroom.extraction.ksef import FA3_NAMESPACE, RemoteResourceError, validate_fa3
from digital_mailroom.extraction.ksef.schema import XSD_DIR, load_schema
from digital_mailroom.tools.synth.ksef_xml import (
    SUMMARY_NET_FIELDS,
    SYSTEM_INFO,
    render_ksef_xml,
)
from digital_mailroom.tools.synth.records import (
    ConsistencyCheck,
    InvoiceRecord,
    VatRate,
    generate_invoice_records,
    record_to_json,
)

OFFICIAL_SAMPLES = sorted((Path(__file__).parents[1] / "fixtures/ksef/official").glob("*.xml"))
NS = {"fa": FA3_NAMESPACE}


@pytest.fixture(scope="module")
def records() -> list[InvoiceRecord]:
    return generate_invoice_records(seed=20261115, count=200)


def _parse(xml: bytes) -> Any:
    return etree.fromstring(xml, etree.XMLParser(no_network=True, resolve_entities=False))


def _text(root: Any, path: str) -> str | None:
    found = root.xpath(f"{path}/text()", namespaces=NS)
    return str(found[0]) if found else None


# ------------------------------------------------------------------ validator


def test_all_official_samples_are_valid() -> None:
    assert len(OFFICIAL_SAMPLES) == 26
    invalid = {path.name: validate_fa3(path.read_bytes()) for path in OFFICIAL_SAMPLES}
    assert {name: errors for name, errors in invalid.items() if errors} == {}


@pytest.mark.parametrize(
    ("xml", "expected"),
    [
        (b"", "Document is empty"),
        (b"<Faktura>", "Premature end of data"),
        (b"<a/>", "No matching global declaration"),
    ],
)
def test_problems_are_reported_not_raised(xml: bytes, expected: str) -> None:
    (problem,) = validate_fa3(xml)
    assert problem.startswith("line 1: ")
    assert expected in problem


def test_schema_errors_name_the_line_and_the_bare_element(records: list[InvoiceRecord]) -> None:
    xml = render_ksef_xml(records[0]).replace(b"<P_15>", b"<P_15>x")
    (problem,) = validate_fa3(xml)
    line = xml[: xml.index(b"<P_15>")].count(b"\n") + 1
    assert problem.startswith(f"line {line}: Element 'P_15': 'x")


def test_external_entities_and_doctypes_are_refused() -> None:
    xml = b'<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x SYSTEM "file:///etc/passwd">]><a>&x;</a>'
    assert validate_fa3(xml) == ["line 1: DOCTYPE declarations are not allowed in a KSeF invoice"]


def test_bundled_schema_has_no_remote_references() -> None:
    for xsd in XSD_DIR.glob("*.xsd"):
        root = _parse(xsd.read_bytes())
        locations = root.xpath(
            "//xsd:import/@schemaLocation | //xsd:include/@schemaLocation",
            namespaces={"xsd": "http://www.w3.org/2001/XMLSchema"},
        )
        assert all("://" not in str(location) for location in locations), xsd.name


def test_remote_schema_reference_fails_instead_of_being_fetched(tmp_path: Path) -> None:
    xsd = tmp_path / "remote.xsd"
    xsd.write_text(
        '<xsd:schema xmlns:xsd="http://www.w3.org/2001/XMLSchema">'
        '<xsd:include schemaLocation="http://example.invalid/types.xsd"/>'
        "</xsd:schema>",
        encoding="utf-8",
    )
    with pytest.raises((RemoteResourceError, etree.XMLSchemaParseError)):
        load_schema(xsd)


# ------------------------------------------------------------------- renderer


def test_rendered_records_are_valid_including_exempt_lines(records: list[InvoiceRecord]) -> None:
    assert any(record.exemption_basis for record in records)
    assert any(record.sale_date != record.issue_date for record in records)
    invalid = {record.number: validate_fa3(render_ksef_xml(record)) for record in records}
    assert {number: errors for number, errors in invalid.items() if errors} == {}


def test_rendering_is_deterministic_and_leaves_the_record_alone(
    records: list[InvoiceRecord],
) -> None:
    record = records[0]
    before = record_to_json(record)
    first = render_ksef_xml(record)
    assert render_ksef_xml(record) == first
    assert record_to_json(record) == before
    assert first.startswith(b'<?xml version="1.0" encoding="UTF-8"?>\n<Faktura xmlns="')


def test_every_rate_maps_to_an_fa3_summary_field() -> None:
    for rate in VatRate:
        assert rate.net_field in SUMMARY_NET_FIELDS
        if rate.vat_field is not None:
            assert rate.vat_field == rate.net_field.replace("P_13_", "P_14_")


def test_summary_follows_schema_order_whatever_the_record_order(
    records: list[InvoiceRecord],
) -> None:
    record = next(record for record in records if len(record.rate_totals) > 1)
    data = record_to_json(record)
    reversed_totals = data | {
        "rate_totals": data["rate_totals"][::-1],
        "defects": [ConsistencyCheck.RATE_TOTALS.value],
    }
    shuffled = InvoiceRecord.model_validate(reversed_totals)
    assert shuffled.rate_totals != record.rate_totals
    assert validate_fa3(render_ksef_xml(shuffled)) == []


def test_round_trip_matches_the_record(records: list[InvoiceRecord]) -> None:
    exempt = next(record for record in records if record.exemption_basis)
    same_day = next(record for record in records if record.sale_date == record.issue_date)
    for record in [*records[:5], exempt, same_day]:
        root = _parse(render_ksef_xml(record))
        assert _text(root, "fa:Naglowek/fa:DataWytworzeniaFa") == (
            f"{record.issue_date.isoformat()}T09:00:00Z"
        )
        assert _text(root, "fa:Naglowek/fa:SystemInfo") == SYSTEM_INFO
        assert _text(root, "fa:Fa/fa:P_2") == record.number
        assert _text(root, "fa:Fa/fa:P_1") == record.issue_date.isoformat()
        expected_p6 = None if record.sale_date == record.issue_date else str(record.sale_date)
        assert _text(root, "fa:Fa/fa:P_6") == expected_p6
        assert _text(root, "fa:Podmiot1/fa:DaneIdentyfikacyjne/fa:NIP") == record.seller.nip
        assert _text(root, "fa:Podmiot2/fa:DaneIdentyfikacyjne/fa:NIP") == record.buyer.nip
        for total in record.rate_totals:
            assert Decimal(_text(root, f"fa:Fa/fa:{total.rate.net_field}") or "") == total.net
            if total.rate.vat_field:
                assert Decimal(_text(root, f"fa:Fa/fa:{total.rate.vat_field}") or "") == total.vat
        assert Decimal(_text(root, "fa:Fa/fa:P_15") or "") == record.total_gross
        rows = root.xpath("fa:Fa/fa:FaWiersz", namespaces=NS)
        assert len(rows) == len(record.lines)
        assert [_text(row, "fa:NrWierszaFa") for row in rows] == [
            str(line.position) for line in record.lines
        ]
        assert _text(root, "fa:Fa/fa:Adnotacje/fa:Zwolnienie/fa:P_19A") == record.exemption_basis
        assert (_text(root, "fa:Fa/fa:Adnotacje/fa:Zwolnienie/fa:P_19N") is None) == bool(
            record.exemption_basis
        )
        assert _text(root, "fa:Fa/fa:Platnosc/fa:TerminPlatnosci/fa:Termin") == str(
            record.payment.due_date
        )
        assert (
            _text(root, "fa:Fa/fa:Platnosc/fa:RachunekBankowy/fa:NrRB")
            == record.payment.bank_account
        )
