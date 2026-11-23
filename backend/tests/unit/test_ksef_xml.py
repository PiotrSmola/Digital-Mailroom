import threading
from collections.abc import Iterator
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from lxml import etree

from digital_mailroom.extraction.ksef import (
    FA3_FORM_VARIANT,
    FA3_NAMESPACE,
    FA3_SYSTEM_CODE,
    RemoteResourceError,
    parse_fa3,
    validate_fa3,
)
from digital_mailroom.extraction.ksef.schema import XSD_DIR, load_schema
from digital_mailroom.tools.synth.ksef_xml import (
    SUMMARY_NET_FIELDS,
    SYSTEM_INFO,
    render_ksef_xml,
)
from digital_mailroom.tools.synth.records import (
    ConsistencyCheck,
    Invoice,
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


@pytest.fixture
def local_server() -> Iterator[tuple[str, list[str]]]:
    """An HTTP server on 127.0.0.1 that serves a valid schema and records every request."""
    requests: list[str] = []
    body = b'<xsd:schema xmlns:xsd="http://www.w3.org/2001/XMLSchema"/>'

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            requests.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "application/xml")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize("statement", ["include", "import"])
def test_remote_schema_reference_is_refused_not_fetched(
    tmp_path: Path, local_server: tuple[str, list[str]], statement: str
) -> None:
    base_url, requests = local_server
    url = f"{base_url}/types.xsd"
    namespace = ' namespace="urn:x"' if statement == "import" else ""
    xsd = tmp_path / "remote.xsd"
    xsd.write_text(
        '<xsd:schema xmlns:xsd="http://www.w3.org/2001/XMLSchema">'
        f'<xsd:{statement}{namespace} schemaLocation="{url}"/>'
        "</xsd:schema>",
        encoding="utf-8",
    )
    # RemoteResourceError (not lxml's generic parse error) proves that the resolver saw
    # and refused the URL; the server proves that nothing was downloaded.
    with pytest.raises(RemoteResourceError, match=r"types\.xsd"):
        load_schema(xsd)
    assert requests == []


def test_local_server_answers_when_asked(local_server: tuple[str, list[str]]) -> None:
    # Guards the test above: the server is reachable, so zero requests means "not fetched".
    import urllib.request

    base_url, requests = local_server
    with urllib.request.urlopen(f"{base_url}/types.xsd", timeout=5) as response:  # noqa: S310
        assert response.status == 200
    assert requests == ["/types.xsd"]


def test_local_schema_without_remote_references_loads(tmp_path: Path) -> None:
    (tmp_path / "types.xsd").write_text(
        '<xsd:schema xmlns:xsd="http://www.w3.org/2001/XMLSchema"/>', encoding="utf-8"
    )
    entry = tmp_path / "entry.xsd"
    entry.write_text(
        '<xsd:schema xmlns:xsd="http://www.w3.org/2001/XMLSchema">'
        '<xsd:include schemaLocation="types.xsd"/>'
        "</xsd:schema>",
        encoding="utf-8",
    )
    assert load_schema(entry) is not None


# ------------------------------------------------------------------ parse_fa3


def test_parse_fa3_returns_the_root_of_a_valid_invoice() -> None:
    xml = OFFICIAL_SAMPLES[0].read_bytes()
    root, problems = parse_fa3(xml)
    assert problems == []
    assert root is not None
    assert etree.QName(root).localname == "Faktura"
    assert _text(root, "fa:Naglowek/fa:WariantFormularza") == FA3_FORM_VARIANT


def test_parse_fa3_keeps_the_root_of_a_schema_invalid_invoice() -> None:
    xml = OFFICIAL_SAMPLES[0].read_bytes()
    broken = xml.replace(b"<P_15>", b"<P_15>x", 1)
    root, problems = parse_fa3(broken)
    assert root is not None
    assert problems and all(problem.startswith("line ") for problem in problems)
    assert problems == validate_fa3(broken)


@pytest.mark.parametrize(
    "xml",
    [
        b"",
        b"<a><b></a>",
        b'<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x SYSTEM "file:///etc/passwd">]><a>&x;</a>',
        b'<!DOCTYPE Faktura SYSTEM "http://127.0.0.1:9/x.dtd"><Faktura/>',
    ],
)
def test_parse_fa3_gives_no_root_for_malformed_or_doctype_documents(xml: bytes) -> None:
    root, problems = parse_fa3(xml)
    assert root is None
    assert problems == validate_fa3(xml)
    assert problems


def test_parse_fa3_never_expands_entities() -> None:
    # Without a DOCTYPE nothing can be declared, so an entity reference is an error;
    # with one, the document is refused before anything is read from it.
    root, problems = parse_fa3(b"<Faktura>&amp;&lt;&x;</Faktura>")
    assert root is None
    assert problems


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


def test_header_uses_the_schema_facts(records: list[InvoiceRecord]) -> None:
    root = _parse(render_ksef_xml(records[0]))
    (form,) = root.xpath("fa:Naglowek/fa:KodFormularza", namespaces=NS)
    assert form.get("kodSystemowy") == FA3_SYSTEM_CODE == "FA (3)"
    assert _text(root, "fa:Naglowek/fa:WariantFormularza") == FA3_FORM_VARIANT == "3"


def test_no_element_is_written_empty(records: list[InvoiceRecord]) -> None:
    no_account = Invoice.model_validate(
        {
            **_invoice_data(records[0]),
            "payment": {**_invoice_data(records[0])["payment"], "form": "1", "bank_account": None},
        }
    )
    for invoice in [*records[:50], no_account]:
        root = _parse(render_ksef_xml(invoice))
        empty = [
            etree.QName(element).localname
            for element in root.iter()
            if len(element) == 0 and not (element.text or "").strip()
        ]
        assert empty == []
    assert _parse(render_ksef_xml(no_account)).xpath("//fa:RachunekBankowy", namespaces=NS) == []


# ------------------------------------------------- lenient invoices FA(3) refuses


def _invoice_data(record: InvoiceRecord) -> dict[str, Any]:
    data = record_to_json(record)
    del data["defects"]
    return data


def test_duplicate_rates_are_refused_with_a_clear_message(records: list[InvoiceRecord]) -> None:
    data = _invoice_data(records[0])
    data["rate_totals"] = [data["rate_totals"][0], data["rate_totals"][0]]
    invoice = Invoice.model_validate(data)
    rate = invoice.rate_totals[0].rate.value
    with pytest.raises(ValueError, match=f"more than once.*'{rate}'"):
        render_ksef_xml(invoice)


@pytest.mark.parametrize(
    ("change", "element"),
    [
        ({"issue_date": "2025-01-15", "sale_date": "2025-01-15"}, "DataWytworzeniaFa"),
        ({"total_gross": "12345678901234567.00"}, "P_15"),
        ({"seller": {"country_code": "ZZ"}}, "KodKraju"),
    ],
)
def test_values_outside_the_schema_raise_instead_of_invalid_xml(
    records: list[InvoiceRecord], change: dict[str, Any], element: str
) -> None:
    data = _invoice_data(records[0])
    for key, value in change.items():
        data[key] = {**data[key], **value} if isinstance(value, dict) else value
    invoice = Invoice.model_validate(data)  # the lenient model accepts it
    with pytest.raises(ValueError, match=f"valid FA\\(3\\) document: line \\d+: .*{element}"):
        render_ksef_xml(invoice)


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
