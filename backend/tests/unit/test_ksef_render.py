"""`render_ksef_xml` checked against the record with independent oracles.

Expectations are computed here from the record's lines and fields (own rounding, own
rate tables); none of the renderer's helpers or `VatRate.net_field` are used.
"""

import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import pytest
from lxml import etree

from digital_mailroom.extraction.ksef import FA3_NAMESPACE, validate_fa3
from digital_mailroom.tools.synth.ksef_xml import render_ksef_xml
from digital_mailroom.tools.synth.records import (
    InvoiceRecord,
    generate_invoice_records,
    record_to_json,
)

NS = {"fa": FA3_NAMESPACE}
SEEDS = (1, 2, 7, 42, 20261115)

# rate code -> (net element, VAT element or None, percent); written out independently.
RATES: dict[str, tuple[str, str | None, int]] = {
    "23": ("P_13_1", "P_14_1", 23),
    "8": ("P_13_2", "P_14_2", 8),
    "5": ("P_13_3", "P_14_3", 5),
    "zw": ("P_13_7", None, 0),
}
RATE_ORDER = ["23", "8", "5", "zw"]
ALL_SUMMARY_ELEMENTS = ["P_13_1", "P_14_1", "P_13_2", "P_14_2", "P_13_3", "P_14_3", "P_13_7"]
EXEMPTION = "art. 43 ust. 1 pkt 37 ustawy o VAT"


def _cents(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _root(xml: bytes) -> Any:
    return etree.fromstring(xml, etree.XMLParser(no_network=True, resolve_entities=False))


def _one(root: Any, path: str) -> str:
    found = root.xpath(path, namespaces=NS)
    assert len(found) == 1, f"{path}: {len(found)} matches"
    return str(found[0].text) if hasattr(found[0], "text") else str(found[0])


def _opt(root: Any, path: str) -> str | None:
    found = root.xpath(path, namespaces=NS)
    assert len(found) <= 1, path
    return None if not found else str(found[0].text)


def _children(root: Any, path: str) -> list[str]:
    (node,) = root.xpath(path, namespaces=NS)
    return [etree.QName(child).localname for child in node]


@pytest.fixture(scope="module")
def sample() -> list[InvoiceRecord]:
    records: list[InvoiceRecord] = []
    for seed in SEEDS:
        records.extend(generate_invoice_records(seed=seed, count=60))
    return records


def make_record(
    base: InvoiceRecord,
    lines: list[tuple[str, str, str]],
    *,
    exemption: str | None = None,
    sale_equals_issue: bool | None = None,
    form: str = "6",
    bank: bool = True,
) -> InvoiceRecord:
    """A record with (quantity, unit price, rate) lines and own arithmetic."""
    data = record_to_json(base)
    rows = []
    per_rate: dict[str, Decimal] = {}
    for position, (qty, price, rate) in enumerate(lines, start=1):
        net = _cents(Decimal(qty) * Decimal(price))
        per_rate[rate] = per_rate.get(rate, Decimal("0.00")) + net
        rows.append(
            {
                "position": position,
                "name": f"Item {position}",
                "unit": "szt.",
                "quantity": qty,
                "unit_net_price": price,
                "net_value": str(net),
                "vat_rate": rate,
            }
        )
    totals = []
    for rate in RATE_ORDER:
        if rate in per_rate:
            net = per_rate[rate]
            vat = _cents(net * RATES[rate][2] / 100)
            totals.append({"rate": rate, "net": str(net), "vat": str(vat)})
    total_net = sum((Decimal(t["net"]) for t in totals), Decimal("0.00"))
    total_vat = sum((Decimal(t["vat"]) for t in totals), Decimal("0.00"))
    data |= {
        "lines": rows,
        "rate_totals": totals,
        "total_net": str(total_net),
        "total_vat": str(total_vat),
        "total_gross": str(total_net + total_vat),
        "exemption_basis": exemption,
    }
    if sale_equals_issue is True:
        data["sale_date"] = data["issue_date"]
    data["payment"] = {
        **data["payment"],
        "form": form,
        "bank_account": data["payment"]["bank_account"] if bank else None,
    }
    if bank and data["payment"]["bank_account"] is None:
        raise AssertionError("base record has no account")
    return InvoiceRecord.model_validate(data)


def assert_matches_record(xml: bytes, record: InvoiceRecord) -> None:
    root = _root(xml)
    assert etree.QName(root).namespace == FA3_NAMESPACE
    assert etree.QName(root).localname == "Faktura"
    assert root.nsmap == {None: FA3_NAMESPACE}
    assert [etree.QName(c).localname for c in root] == ["Naglowek", "Podmiot1", "Podmiot2", "Fa"]

    # Naglowek
    kod = root.xpath("fa:Naglowek/fa:KodFormularza", namespaces=NS)[0]
    assert kod.text == "FA"
    assert dict(kod.attrib) == {"kodSystemowy": "FA (3)", "wersjaSchemy": "1-0E"}
    assert _one(root, "fa:Naglowek/fa:WariantFormularza") == "3"
    assert _one(root, "fa:Naglowek/fa:DataWytworzeniaFa") == f"{record.issue_date}T09:00:00Z"
    assert _one(root, "fa:Naglowek/fa:SystemInfo") == "Digital-Mailroom synth"

    # Podmioty
    for tag, party in (("Podmiot1", record.seller), ("Podmiot2", record.buyer)):
        base = f"fa:{tag}"
        assert _one(root, f"{base}/fa:DaneIdentyfikacyjne/fa:NIP") == party.nip
        assert _one(root, f"{base}/fa:DaneIdentyfikacyjne/fa:Nazwa") == party.name
        assert _one(root, f"{base}/fa:Adres/fa:KodKraju") == party.country_code
        assert _one(root, f"{base}/fa:Adres/fa:AdresL1") == party.address_line1
        assert _one(root, f"{base}/fa:Adres/fa:AdresL2") == party.address_line2
    assert _children(root, "fa:Podmiot1") == ["DaneIdentyfikacyjne", "Adres"]
    assert _children(root, "fa:Podmiot2") == ["DaneIdentyfikacyjne", "Adres", "JST", "GV"]
    assert _one(root, "fa:Podmiot2/fa:JST") == "2"
    assert _one(root, "fa:Podmiot2/fa:GV") == "2"

    # Fa header fields
    fa = "fa:Fa"
    assert _one(root, f"{fa}/fa:KodWaluty") == record.currency == "PLN"
    assert _one(root, f"{fa}/fa:P_1") == record.issue_date.isoformat()
    assert _one(root, f"{fa}/fa:P_1M") == record.place_of_issue
    assert _one(root, f"{fa}/fa:P_2") == record.number
    if record.sale_date != record.issue_date:
        assert _one(root, f"{fa}/fa:P_6") == record.sale_date.isoformat()
    else:
        assert root.xpath(f"{fa}/fa:P_6", namespaces=NS) == []

    # Summary: recomputed from the lines
    per_rate: dict[str, Decimal] = {}
    for line in record.lines:
        per_rate[line.vat_rate.value] = per_rate.get(line.vat_rate.value, Decimal(0)) + (
            line.net_value
        )
    expected_elements: list[str] = []
    net_sum = Decimal("0.00")
    vat_sum = Decimal("0.00")
    for rate in RATE_ORDER:
        if rate not in per_rate:
            continue
        net_el, vat_el, percent = RATES[rate]
        net = per_rate[rate]
        assert _one(root, f"{fa}/fa:{net_el}") == f"{net}"
        expected_elements.append(net_el)
        net_sum += net
        if vat_el is None:
            continue
        vat = _cents(net * percent / 100)
        assert _one(root, f"{fa}/fa:{vat_el}") == f"{vat}"
        expected_elements.append(vat_el)
        vat_sum += vat
    present = [
        etree.QName(c).localname
        for c in root.xpath(f"{fa}/*", namespaces=NS)
        if etree.QName(c).localname in ALL_SUMMARY_ELEMENTS
    ]
    assert present == expected_elements  # no extra summary element, schema order
    assert _one(root, f"{fa}/fa:P_15") == f"{net_sum + vat_sum}"
    if "zw" in per_rate:
        assert root.xpath(f"{fa}/fa:P_14_7", namespaces=NS) == []

    # Adnotacje
    notes = f"{fa}/fa:Adnotacje"
    assert _children(root, notes) == [
        "P_16", "P_17", "P_18", "P_18A", "Zwolnienie", "NoweSrodkiTransportu", "P_23", "PMarzy",
    ]  # fmt: skip
    for flag in ("P_16", "P_17", "P_18", "P_18A", "P_23"):
        assert _one(root, f"{notes}/fa:{flag}") == "2"
    if "zw" in per_rate:
        assert _children(root, f"{notes}/fa:Zwolnienie") == ["P_19", "P_19A"]
        assert _one(root, f"{notes}/fa:Zwolnienie/fa:P_19") == "1"
        assert _one(root, f"{notes}/fa:Zwolnienie/fa:P_19A") == record.exemption_basis
    else:
        assert _children(root, f"{notes}/fa:Zwolnienie") == ["P_19N"]
        assert _one(root, f"{notes}/fa:Zwolnienie/fa:P_19N") == "1"
    assert _children(root, f"{notes}/fa:NoweSrodkiTransportu") == ["P_22N"]
    assert _one(root, f"{notes}/fa:NoweSrodkiTransportu/fa:P_22N") == "1"
    assert _children(root, f"{notes}/fa:PMarzy") == ["P_PMarzyN"]
    assert _one(root, f"{notes}/fa:PMarzy/fa:P_PMarzyN") == "1"
    assert _one(root, f"{fa}/fa:RodzajFaktury") == "VAT"

    # Fa child order (top level)
    names = [etree.QName(c).localname for c in root.xpath(f"{fa}/*", namespaces=NS)]
    head = ["KodWaluty", "P_1", "P_1M", "P_2"] + (
        ["P_6"] if record.sale_date != record.issue_date else []
    )
    n_rows = len(record.lines)
    assert names == [*head, *expected_elements, "P_15", "Adnotacje", "RodzajFaktury"] + [
        "FaWiersz"
    ] * n_rows + ["Platnosc"]

    # Lines
    rows = root.xpath(f"{fa}/fa:FaWiersz", namespaces=NS)
    assert len(rows) == len(record.lines)
    for index, (row, line) in enumerate(zip(rows, record.lines, strict=True), start=1):
        assert [etree.QName(c).localname for c in row] == [
            "NrWierszaFa", "P_7", "P_8A", "P_8B", "P_9A", "P_11", "P_12",
        ]  # fmt: skip
        assert _one(row, "fa:NrWierszaFa") == str(index)
        assert _one(row, "fa:P_7") == line.name
        assert _one(row, "fa:P_8A") == line.unit
        assert Decimal(_one(row, "fa:P_8B")) == line.quantity
        assert Decimal(_one(row, "fa:P_9A")) == line.unit_net_price
        assert _one(row, "fa:P_11") == f"{line.net_value}"
        assert _one(row, "fa:P_12") == line.vat_rate.value

    # Platnosc
    pay = f"{fa}/fa:Platnosc"
    assert _one(root, f"{pay}/fa:TerminPlatnosci/fa:Termin") == record.payment.due_date.isoformat()
    assert _one(root, f"{pay}/fa:FormaPlatnosci") == record.payment.form.value
    account = record.payment.bank_account
    if account is None:
        assert root.xpath(f"{pay}/fa:RachunekBankowy", namespaces=NS) == []
        assert _children(root, pay) == ["TerminPlatnosci", "FormaPlatnosci"]
    else:
        assert _one(root, f"{pay}/fa:RachunekBankowy/fa:NrRB") == account
        assert _children(root, pay) == ["TerminPlatnosci", "FormaPlatnosci", "RachunekBankowy"]


# ------------------------------------------------------------------ the sample


def test_sample_covers_the_interesting_cases(sample: list[InvoiceRecord]) -> None:
    rates = {line.vat_rate.value for record in sample for line in record.lines}
    assert rates == {"23", "8", "5", "zw"}
    assert any(r.sale_date == r.issue_date for r in sample)
    assert any(r.sale_date != r.issue_date for r in sample)
    assert any(len(r.rate_totals) >= 2 for r in sample)


def test_every_mapped_element_matches_the_record(sample: list[InvoiceRecord]) -> None:
    for record in sample:
        assert_matches_record(render_ksef_xml(record), record)


def test_large_sample_is_schema_valid(sample: list[InvoiceRecord]) -> None:
    assert len(sample) == 300
    failures = {r.number: e for r in sample if (e := validate_fa3(render_ksef_xml(r)))}
    assert failures == {}


def test_declaration_and_trailing_newline(sample: list[InvoiceRecord]) -> None:
    for record in sample[:20]:
        xml = render_ksef_xml(record)
        assert xml.startswith(b'<?xml version="1.0" encoding="UTF-8"?>\n<Faktura xmlns="')
        assert xml.endswith(b"</Faktura>\n")
        assert not xml.endswith(b"\n\n")
        assert xml.count(b"<?xml") == 1
        assert b"\r" not in xml
        xml.decode("utf-8")


def test_output_is_byte_deterministic_across_calls_and_regenerations() -> None:
    first = [render_ksef_xml(r) for r in generate_invoice_records(seed=5, count=30)]
    second = [render_ksef_xml(r) for r in generate_invoice_records(seed=5, count=30)]
    assert first == second
    assert len(set(first)) == 30


def test_polish_characters_are_raw_utf8_and_special_characters_escaped(
    sample: list[InvoiceRecord],
) -> None:
    base = sample[0]
    data = record_to_json(base)
    data["lines"][0]["name"] = 'Zażółć gęślą jaźń & "cudzysłów" <b> > x'
    data["place_of_issue"] = "Łódź"
    record = InvoiceRecord.model_validate(data)
    xml = render_ksef_xml(record)
    assert "Zażółć gęślą jaźń".encode() in xml
    assert b"&amp;" in xml
    assert b"<b>" not in xml
    assert_matches_record(xml, record)
    assert validate_fa3(xml) == []


# ---------------------------------------------------------- constructed records


@pytest.fixture(scope="module")
def base(sample: list[InvoiceRecord]) -> InvoiceRecord:
    return next(r for r in sample if r.payment.bank_account and r.sale_date != r.issue_date)


@pytest.mark.parametrize("rate", RATE_ORDER)
def test_single_rate_documents(base: InvoiceRecord, rate: str) -> None:
    exemption = EXEMPTION if rate == "zw" else None
    record = make_record(base, [("3", "19.99", rate)], exemption=exemption)
    xml = render_ksef_xml(record)
    assert_matches_record(xml, record)
    assert validate_fa3(xml) == []
    root = _root(xml)
    net_el, vat_el, _ = RATES[rate]
    assert _opt(root, f"fa:Fa/fa:{net_el}") == f"{_cents(Decimal('59.97'))}"
    for other_net, other_vat, _ in (v for k, v in RATES.items() if k != rate):
        assert root.xpath(f"fa:Fa/fa:{other_net}", namespaces=NS) == []
        if other_vat:
            assert root.xpath(f"fa:Fa/fa:{other_vat}", namespaces=NS) == []
    if vat_el is None:
        assert root.xpath("fa:Fa/fa:P_14_7", namespaces=NS) == []
        assert not root.xpath("fa:Fa/*[starts-with(local-name(), 'P_14')]", namespaces=NS)


def test_all_four_rates_in_one_document(base: InvoiceRecord) -> None:
    record = make_record(
        base,
        [("1", "10.00", "zw"), ("2", "5.55", "5"), ("1", "100.00", "23"), ("4", "2.50", "8")],
        exemption=EXEMPTION,
    )
    xml = render_ksef_xml(record)
    assert_matches_record(xml, record)
    assert validate_fa3(xml) == []
    root = _root(xml)
    assert _one(root, "fa:Fa/fa:P_15") == "155.46"  # 10.00 + (11.10+0.56) + 123.00 + (10.00+0.80)
    # P_12 per line keeps the record order, not the schema order.
    codes = [e.text for e in root.xpath("fa:Fa/fa:FaWiersz/fa:P_12", namespaces=NS)]
    assert codes == ["zw", "5", "23", "8"]


def test_vat_is_rounded_half_up_on_the_per_rate_sum(base: InvoiceRecord) -> None:
    # 0.10 * 23% = 0.023 -> 0.02; 0.50 * 23% = 0.115 -> 0.12 (half up).
    record = make_record(base, [("1", "0.50", "23")])
    root = _root(render_ksef_xml(record))
    assert _one(root, "fa:Fa/fa:P_14_1") == "0.12"
    assert _one(root, "fa:Fa/fa:P_15") == "0.62"


@pytest.mark.parametrize("same_day", [True, False])
def test_p6_iff_sale_date_differs(base: InvoiceRecord, same_day: bool) -> None:
    record = make_record(base, [("1", "10.00", "23")], sale_equals_issue=same_day)
    assert (record.sale_date == record.issue_date) is same_day
    root = _root(render_ksef_xml(record))
    assert bool(root.xpath("fa:Fa/fa:P_6", namespaces=NS)) is (not same_day)


def test_exemption_block_switches_on_the_basis(base: InvoiceRecord) -> None:
    plain = _root(render_ksef_xml(make_record(base, [("1", "10.00", "23")])))
    exempt = _root(render_ksef_xml(make_record(base, [("1", "10.00", "zw")], exemption=EXEMPTION)))
    z = "fa:Fa/fa:Adnotacje/fa:Zwolnienie"
    assert plain.xpath(f"{z}/fa:P_19 | {z}/fa:P_19A", namespaces=NS) == []
    assert _one(plain, f"{z}/fa:P_19N") == "1"
    assert exempt.xpath(f"{z}/fa:P_19N", namespaces=NS) == []
    assert _one(exempt, f"{z}/fa:P_19") == "1"
    assert _one(exempt, f"{z}/fa:P_19A") == EXEMPTION


def test_six_lines_keep_order_and_numbering(base: InvoiceRecord) -> None:
    spec = [(str(i), f"{i}.10", RATE_ORDER[i % 3]) for i in range(1, 7)]
    record = make_record(base, spec)
    xml = render_ksef_xml(record)
    assert_matches_record(xml, record)
    root = _root(xml)
    assert [e.text for e in root.xpath("fa:Fa/fa:FaWiersz/fa:NrWierszaFa", namespaces=NS)] == [
        "1", "2", "3", "4", "5", "6",
    ]  # fmt: skip
    assert [e.text for e in root.xpath("fa:Fa/fa:FaWiersz/fa:P_7", namespaces=NS)] == [
        f"Item {i}" for i in range(1, 7)
    ]
    assert validate_fa3(xml) == []


@pytest.mark.parametrize("form", ["1", "2", "3", "4", "5", "6", "7"])
@pytest.mark.parametrize("bank", [True, False])
def test_payment_block(base: InvoiceRecord, form: str, bank: bool) -> None:
    if form == "6" and not bank:
        pytest.skip("a transfer without an account is an invalid record")
    record = make_record(base, [("1", "10.00", "23")], form=form, bank=bank)
    xml = render_ksef_xml(record)
    assert_matches_record(xml, record)
    root = _root(xml)
    assert _one(root, "fa:Fa/fa:Platnosc/fa:FormaPlatnosci") == form
    assert bool(root.xpath("fa:Fa/fa:Platnosc/fa:RachunekBankowy", namespaces=NS)) is bank
    assert validate_fa3(xml) == []


# ------------------------------------------------------------- number format


NUMERIC_ELEMENTS = ("P_8B", "P_9A", "P_11", "P_13_1", "P_14_1", "P_13_7", "P_15")
_EXPONENT = re.compile(r"[eE]")


@pytest.mark.parametrize(
    "spec",
    [
        [("1", "0.00000001", "23")],
        [("0.000001", "0.01", "23")],
        [("1000000", "0.00000001", "23")],
        [("1E+3", "1E+2", "23")],
        [("99999", "9999999.99", "23")],
        [("1", "10000000000", "zw")],
    ],
)
def test_no_numeric_value_is_written_in_exponent_form(
    base: InvoiceRecord, spec: list[tuple[str, str, str]]
) -> None:
    exemption = EXEMPTION if any(rate == "zw" for _, _, rate in spec) else None
    record = make_record(base, spec, exemption=exemption)
    xml = render_ksef_xml(record)
    root = _root(xml)
    values = [
        e.text for name in NUMERIC_ELEMENTS for e in root.xpath(f"//fa:{name}", namespaces=NS)
    ]
    assert values
    assert [v for v in values if v is None or _EXPONENT.search(v)] == []
    assert [v for v in values if not re.fullmatch(r"-?\d+(\.\d+)?", v or "")] == []
    assert_matches_record(xml, record)
    assert validate_fa3(xml) == []


def test_amounts_have_exactly_two_places_and_quantities_no_trailing_zeros(
    sample: list[InvoiceRecord],
) -> None:
    for record in sample[:100]:
        root = _root(render_ksef_xml(record))
        for name in ("P_11", "P_13_1", "P_14_1", "P_13_2", "P_14_2", "P_13_3", "P_14_3", "P_15"):
            for e in root.xpath(f"//fa:{name}", namespaces=NS):
                assert re.fullmatch(r"\d+\.\d\d", e.text), (name, e.text)
        for e in root.xpath("//fa:P_8B", namespaces=NS):
            assert re.fullmatch(r"\d+(\.\d*[1-9])?", e.text), e.text
        for e in root.xpath("//fa:P_9A", namespaces=NS):
            assert re.fullmatch(r"\d+\.\d\d+", e.text), e.text


def test_record_is_not_mutated_by_rendering(sample: list[InvoiceRecord]) -> None:
    record = sample[3]
    before = record.model_dump_json()
    render_ksef_xml(record)
    assert record.model_dump_json() == before
