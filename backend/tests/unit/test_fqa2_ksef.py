"""Final-pass gap tests for `parse_fa3`, the KSeF renderer on lenient invoices and the
nested `.editorconfig` files of the bundled official KSeF material."""

import socket
from decimal import Decimal
from pathlib import Path
from typing import Any, NoReturn

import pytest
from lxml import etree
from pydantic import ValidationError

from digital_mailroom.extraction.ksef import FA3_NAMESPACE, parse_fa3, validate_fa3
from digital_mailroom.extraction.ksef.schema import XSD_DIR
from digital_mailroom.tools.synth.ksef_xml import render_ksef_xml
from digital_mailroom.tools.synth.records import (
    Invoice,
    InvoiceRecord,
    VatRate,
    generate_invoice_records,
    record_to_json,
)

OFFICIAL_DIR = Path(__file__).parents[1] / "fixtures/ksef/official"
OFFICIAL_SAMPLES = sorted(OFFICIAL_DIR.glob("*.xml"))
NS = {"fa": FA3_NAMESPACE}


@pytest.fixture(scope="module")
def records() -> list[InvoiceRecord]:
    return generate_invoice_records(seed=20261115, count=60)


def _lenient(record: InvoiceRecord, **changes: Any) -> Invoice:
    data = record_to_json(record)
    del data["defects"]
    for key, value in changes.items():
        data[key] = {**data[key], **value} if isinstance(value, dict) else value
    return Invoice.model_validate(data)


def _all_elements(root: Any) -> list[Any]:
    return [e for e in root.iter() if isinstance(e.tag, str)]


# =================================================================== parse_fa3


def test_official_samples_exist() -> None:
    assert len(OFFICIAL_SAMPLES) >= 3


@pytest.mark.parametrize("sample", OFFICIAL_SAMPLES, ids=lambda p: p.name)
def test_parse_fa3_agrees_with_validate_fa3_on_official_samples(sample: Path) -> None:
    xml = sample.read_bytes()
    root, problems = parse_fa3(xml)
    assert root is not None
    assert problems == validate_fa3(xml) == []


def test_root_of_a_rendered_invoice_is_usable_for_namespaced_xpath(
    records: list[InvoiceRecord],
) -> None:
    record = records[3]
    root, problems = parse_fa3(render_ksef_xml(record))
    assert problems == []
    assert root is not None
    assert root.tag == f"{{{FA3_NAMESPACE}}}Faktura"
    assert root.nsmap == {None: FA3_NAMESPACE}
    assert root.xpath("string(fa:Fa/fa:P_2)", namespaces=NS) == record.number
    assert root.xpath("string(fa:Podmiot1/fa:DaneIdentyfikacyjne/fa:NIP)", namespaces=NS) == (
        record.seller.nip
    )
    assert len(root.xpath("fa:Fa/fa:FaWiersz", namespaces=NS)) == len(record.lines)
    assert root.getroottree().getroot() is root


def test_root_of_a_schema_invalid_invoice_is_still_readable(
    records: list[InvoiceRecord],
) -> None:
    record = records[4]
    xml = render_ksef_xml(record)
    broken = xml.replace(b"<P_15>", b"<P_15>x", 1)
    assert broken != xml
    root, problems = parse_fa3(broken)
    assert root is not None
    assert any("P_15" in problem for problem in problems)
    assert root.xpath("string(fa:Fa/fa:P_2)", namespaces=NS) == record.number
    assert root.xpath("string(fa:Fa/fa:P_15)", namespaces=NS).startswith("x")


def test_wrong_namespace_gives_a_root_and_problems() -> None:
    xml = b'<?xml version="1.0"?><Faktura xmlns="urn:other"><a/></Faktura>'
    root, problems = parse_fa3(xml)
    assert root is not None
    assert root.tag == "{urn:other}Faktura"
    assert problems
    assert problems == validate_fa3(xml)


@pytest.mark.parametrize(
    "xml",
    [
        b"",
        b"   ",
        b"not xml",
        b"<a>",
        b"<a></b>",
        b"<a/><b/>",
        b'<?xml version="1.0" encoding="UTF-8"?>\n<a>\xff</a>',
        b'<!DOCTYPE a [<!ENTITY x "y">]><a>&x;</a>',
        b'<?xml version="1.0"?><!DOCTYPE a SYSTEM "http://127.0.0.1:9/a.dtd"><a/>',
        b'<!DOCTYPE a [<!ENTITY % p SYSTEM "file:///etc/passwd">%p;]><a/>',
    ],
)
def test_malformed_or_doctype_input_gives_no_root_and_the_same_problems(xml: bytes) -> None:
    root, problems = parse_fa3(xml)
    assert root is None
    assert problems
    assert all(problem.startswith("line ") for problem in problems)
    assert problems == validate_fa3(xml)


def test_truncated_rendered_invoice_gives_no_root(records: list[InvoiceRecord]) -> None:
    xml = render_ksef_xml(records[0])
    root, problems = parse_fa3(xml[: len(xml) // 2])
    assert root is None
    assert problems


def _refuse_network(*_: Any, **__: Any) -> NoReturn:
    raise AssertionError("network access while parsing")


@pytest.fixture
def socket_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket.socket, "connect", _refuse_network)
    monkeypatch.setattr(socket.socket, "connect_ex", _refuse_network)
    monkeypatch.setattr(socket, "getaddrinfo", _refuse_network)
    monkeypatch.setattr(socket, "gethostbyname", _refuse_network)
    monkeypatch.setattr(socket, "create_connection", _refuse_network)


def test_parse_fa3_touches_no_network(socket_guard: None, records: list[InvoiceRecord]) -> None:
    valid = render_ksef_xml(records[0])
    remote_hint = valid.replace(
        b"<Faktura ",
        b'<Faktura xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        b'xsi:schemaLocation="http://crd.gov.pl/x http://example.invalid/x.xsd" ',
        1,
    )
    assert remote_hint != valid
    documents = [
        valid,
        valid.replace(b"<P_15>", b"<P_15>x", 1),
        remote_hint,
        b'<!DOCTYPE Faktura SYSTEM "http://example.invalid/x.dtd"><Faktura/>',
        b'<!DOCTYPE a [<!ENTITY x SYSTEM "http://example.invalid/e">]><a>&x;</a>',
        b'<?xml version="1.0"?><a xmlns:xi="http://www.w3.org/2001/XInclude">'
        b'<xi:include href="http://example.invalid/i.xml"/></a>',
    ]
    for xml in documents:
        parse_fa3(xml)  # the guard raises AssertionError on any connection attempt


def test_xxe_content_never_reaches_the_problems(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET-CONTENT", encoding="utf-8")
    xml = (
        f'<?xml version="1.0"?><!DOCTYPE Faktura [<!ENTITY x SYSTEM "{secret.as_uri()}">]>'
        f'<Faktura xmlns="{FA3_NAMESPACE}">&x;</Faktura>'
    ).encode()
    root, problems = parse_fa3(xml)
    assert root is None
    assert "TOP-SECRET" not in " ".join(problems)


def test_problems_do_not_leak_between_parse_calls(records: list[InvoiceRecord]) -> None:
    valid = render_ksef_xml(records[0])
    parse_fa3(b"<a></b>")
    parse_fa3(valid.replace(b"<P_15>", b"<P_15>x", 1))
    assert parse_fa3(valid)[1] == []


# ======================================================== renderer, lenient input


@pytest.mark.parametrize("with_account", [True, False])
@pytest.mark.parametrize("with_basis", [True, False])
def test_none_optionals_never_leave_empty_or_literal_none(
    records: list[InvoiceRecord], with_account: bool, with_basis: bool
) -> None:
    base = records[0]
    payment = dict(record_to_json(base)["payment"])
    payment["bank_account"] = payment["bank_account"] if with_account else None
    invoice = _lenient(
        base,
        payment=payment,
        exemption_basis="art. 43 ust. 1 pkt 37 ustawy o VAT" if with_basis else None,
    )
    xml = render_ksef_xml(invoice)
    root, problems = parse_fa3(xml)
    assert problems == []
    assert root is not None
    assert b"None" not in xml
    for element in _all_elements(root):
        assert len(element) or (element.text or "").strip(), etree.QName(element).localname
    assert bool(root.xpath("//fa:NrRB", namespaces=NS)) is with_account
    assert bool(root.xpath("//fa:RachunekBankowy", namespaces=NS)) is with_account
    assert bool(root.xpath("//fa:P_19A", namespaces=NS)) is with_basis
    assert bool(root.xpath("//fa:P_19", namespaces=NS)) is with_basis
    assert bool(root.xpath("//fa:P_19N", namespaces=NS)) is not with_basis


@pytest.mark.parametrize(
    ("changes", "element"),
    [
        ({"issue_date": "2025-08-31", "sale_date": "2025-08-31"}, "DataWytworzeniaFa"),
        ({"seller": {"country_code": "ZZ"}}, "KodKraju"),
        ({"buyer": {"country_code": "XX"}}, "KodKraju"),
    ],
)
def test_out_of_schema_input_names_the_number_and_quotes_the_validator(
    records: list[InvoiceRecord], changes: dict[str, Any], element: str
) -> None:
    record = records[1]
    with pytest.raises(ValueError) as info:
        render_ksef_xml(_lenient(record, **changes))
    message = str(info.value)
    assert repr(record.number) in message
    assert "valid FA(3) document" in message
    detail = message.split("valid FA(3) document: ", 1)[1]
    assert all(part.startswith("line ") for part in detail.split("; "))
    assert element in message
    assert "{" + FA3_NAMESPACE not in message  # names are printed bare, as validate_fa3 does


def test_an_amount_the_model_refuses_is_still_refused_by_the_renderer(
    records: list[InvoiceRecord],
) -> None:
    # The model refuses more than 16 integer digits, like FA(3); bypass validation
    # (`model_copy`) to reach the renderer's own schema check.
    record = records[1]
    with pytest.raises(ValidationError, match="16 digits before the decimal point"):
        _lenient(record, total_gross="12345678901234567.00")
    broken = record.model_copy(update={"total_gross": Decimal("12345678901234567.00")})
    with pytest.raises(ValueError, match=r"valid FA\(3\) document: line \d+: .*P_15"):
        render_ksef_xml(broken)


def test_schema_limits_are_exact_at_the_boundaries(records: list[InvoiceRecord]) -> None:
    first_day = _lenient(records[0], issue_date="2025-09-01", sale_date="2025-09-01")
    assert validate_fa3(render_ksef_xml(first_day)) == []
    sixteen_digits = _lenient(records[0], total_gross="9999999999999999.00")
    assert validate_fa3(render_ksef_xml(sixteen_digits)) == []


@pytest.mark.parametrize("rate", list(VatRate))
def test_every_duplicated_rate_is_refused_and_named(
    records: list[InvoiceRecord], rate: VatRate
) -> None:
    entry = {"rate": rate.value, "net": "10.00", "vat": "0.00"}
    invoice = _lenient(records[0], rate_totals=[entry, dict(entry, net="20.00")])
    with pytest.raises(ValueError, match="more than once") as info:
        render_ksef_xml(invoice)
    assert repr(rate.value) in str(info.value)
    assert "one summary field per rate" in str(info.value)


def test_several_duplicated_rates_are_all_listed_once(records: list[InvoiceRecord]) -> None:
    def entry(rate: str) -> dict[str, str]:
        return {"rate": rate, "net": "1.00", "vat": "0.00"}

    totals = [entry("23"), entry("8"), entry("23"), entry("8"), entry("zw")]
    with pytest.raises(ValueError) as info:
        render_ksef_xml(_lenient(records[0], rate_totals=totals))
    message = str(info.value)
    assert message.count("'23'") == 1
    assert message.count("'8'") == 1
    assert "'zw'" not in message


def _zero_rate_invoice(base: InvoiceRecord) -> Invoice:
    data = record_to_json(base)
    lines = [{**line, "vat_rate": "0 KR"} for line in data["lines"]]
    net = data["total_net"]
    return _lenient(
        base,
        lines=lines,
        rate_totals=[{"rate": "0 KR", "net": net, "vat": "0.00"}],
        total_vat="0.00",
        total_gross=net,
        exemption_basis=None,
    )


def test_zero_rate_path_is_valid_and_has_no_vat_element(records: list[InvoiceRecord]) -> None:
    invoice = _zero_rate_invoice(records[0])
    root, problems = parse_fa3(render_ksef_xml(invoice))
    assert problems == []
    assert root is not None
    assert root.xpath("string(fa:Fa/fa:P_13_6_1)", namespaces=NS) == str(invoice.total_net)
    assert root.xpath("fa:Fa/fa:P_14_6_1", namespaces=NS) == []
    assert root.xpath("fa:Fa/fa:P_14_6", namespaces=NS) == []
    assert root.xpath("fa:Fa/fa:P_13_1", namespaces=NS) == []
    assert set(root.xpath("fa:Fa/fa:FaWiersz/fa:P_12/text()", namespaces=NS)) == {"0 KR"}
    assert root.xpath("string(fa:Fa/fa:P_15)", namespaces=NS) == str(invoice.total_gross)


def test_zero_rate_mixed_with_other_rates_follows_schema_order(
    records: list[InvoiceRecord],
) -> None:
    totals = [
        {"rate": "zw", "net": "5.00", "vat": "0.00"},
        {"rate": "0 KR", "net": "4.00", "vat": "0.00"},
        {"rate": "8", "net": "100.00", "vat": "8.00"},
        {"rate": "23", "net": "200.00", "vat": "46.00"},
    ]
    invoice = _lenient(
        records[0],
        rate_totals=totals,
        total_net="309.00",
        total_vat="54.00",
        total_gross="363.00",
        exemption_basis="art. 43 ust. 1 pkt 37 ustawy o VAT",
    )
    root, problems = parse_fa3(render_ksef_xml(invoice))
    assert problems == []
    assert root is not None
    summary = [
        etree.QName(e).localname
        for e in root.xpath("fa:Fa/*", namespaces=NS)
        if etree.QName(e).localname.startswith(("P_13_", "P_14_"))
    ]
    assert summary == ["P_13_1", "P_14_1", "P_13_2", "P_14_2", "P_13_6_1", "P_13_7"]


def test_render_is_pure_for_a_lenient_invoice(records: list[InvoiceRecord]) -> None:
    invoice = _zero_rate_invoice(records[5])
    before = invoice.model_dump_json()
    assert render_ksef_xml(invoice) == render_ksef_xml(invoice)
    assert invoice.model_dump_json() == before


# ================================================= renderer, optional invoice fields

NO_PAYMENT = {"due_date": None, "form": None, "bank_account": None}


def _valid_root(invoice: Invoice) -> Any:
    """The rendered document, checked: schema-valid, no empty element, no "None"."""
    xml = render_ksef_xml(invoice)
    root, problems = parse_fa3(xml)
    assert problems == []
    assert root is not None
    assert b"None" not in xml
    for element in _all_elements(root):
        assert len(element) or (element.text or "").strip(), etree.QName(element).localname
    return root


def _payment_children(root: Any) -> list[str]:
    return [etree.QName(e).localname for e in root.xpath("fa:Fa/fa:Platnosc/*", namespaces=NS)]


@pytest.mark.parametrize("with_due_date", [True, False])
@pytest.mark.parametrize("with_account", [True, False])
def test_paid_invoice_has_zaplacono_and_its_date_first(
    records: list[InvoiceRecord], with_due_date: bool, with_account: bool
) -> None:
    base = records[0]
    payment = {
        **record_to_json(base)["payment"],
        "paid": True,
        "payment_date": "2026-11-20",
        "due_date": base.payment.due_date.isoformat() if with_due_date else None,
        "bank_account": base.payment.bank_account if with_account else None,
    }
    root = _valid_root(_lenient(base, payment=payment))
    expected = ["Zaplacono", "DataZaplaty"]
    expected += ["TerminPlatnosci"] if with_due_date else []
    expected += ["FormaPlatnosci"]
    expected += ["RachunekBankowy"] if with_account and base.payment.bank_account else []
    assert _payment_children(root) == expected
    assert root.xpath("string(fa:Fa/fa:Platnosc/fa:Zaplacono)", namespaces=NS) == "1"
    assert root.xpath("string(fa:Fa/fa:Platnosc/fa:DataZaplaty)", namespaces=NS) == "2026-11-20"


def test_official_sample_1_payment_is_rendered_like_the_sample(
    records: list[InvoiceRecord],
) -> None:
    # Sample 1: a paid transfer without a due date or an account.
    sample, _ = parse_fa3((OFFICIAL_DIR / "FA_3_Przyklad_1.xml").read_bytes())
    assert sample is not None
    payment = {**NO_PAYMENT, "form": "6", "paid": True, "payment_date": "2026-01-27"}
    root = _valid_root(_lenient(records[0], payment=payment))
    assert _payment_children(root) == _payment_children(sample)
    for tag in ("Zaplacono", "DataZaplaty", "FormaPlatnosci"):
        path = f"string(fa:Fa/fa:Platnosc/fa:{tag})"
        assert root.xpath(path, namespaces=NS) == sample.xpath(path, namespaces=NS)


@pytest.mark.parametrize(
    ("payment", "message"),
    [
        ({"paid": True, "payment_date": None}, "paid invoice needs a payment date"),
        ({"paid": False, "payment_date": "2026-11-20"}, "payment date needs a paid invoice"),
    ],
)
def test_a_paid_state_fa3_cannot_write_is_refused(
    records: list[InvoiceRecord], payment: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        render_ksef_xml(_lenient(records[0], payment=payment))


def test_an_invoice_without_payment_details_has_no_platnosc(
    records: list[InvoiceRecord],
) -> None:
    # Like official sample 26: no payment block and one-line addresses.
    base = records[2]
    one_line = {"address_line1": "Akacjowa 1, 00-001 Warszawa", "address_line2": None}
    root = _valid_root(
        _lenient(base, payment=NO_PAYMENT, place_of_issue=None, seller=one_line, buyer=one_line)
    )
    assert root.xpath("//fa:Platnosc", namespaces=NS) == []
    assert root.xpath("//fa:P_1M", namespaces=NS) == []
    assert root.xpath("//fa:AdresL2", namespaces=NS) == []
    assert root.xpath("//fa:AdresL1/text()", namespaces=NS) == [one_line["address_line1"]] * 2
    sample, _ = parse_fa3((OFFICIAL_DIR / "FA_3_Przyklad_26.xml").read_bytes())
    assert sample is not None
    assert sample.xpath("//fa:Platnosc", namespaces=NS) == []


@pytest.mark.parametrize(
    ("payment", "children"),
    [
        ({"form": None}, ["TerminPlatnosci", "RachunekBankowy"]),
        ({"due_date": None}, ["FormaPlatnosci", "RachunekBankowy"]),
        ({"due_date": None, "bank_account": None}, ["FormaPlatnosci"]),
        ({"form": None, "bank_account": None}, ["TerminPlatnosci"]),
        ({"due_date": None, "form": None}, ["RachunekBankowy"]),
    ],
)
def test_each_missing_payment_detail_leaves_only_its_element_out(
    records: list[InvoiceRecord], payment: dict[str, Any], children: list[str]
) -> None:
    base = next(r for r in records if r.payment.bank_account is not None)
    assert _payment_children(_valid_root(_lenient(base, payment=payment))) == children


@pytest.mark.parametrize(
    "missing",
    [("unit", "quantity", "unit_net_price"), ("quantity",), ("unit_net_price",), ("unit",)],
    ids="+".join,
)
def test_lines_without_unit_quantity_or_price_are_valid(
    records: list[InvoiceRecord], missing: tuple[str, ...]
) -> None:
    base = records[1]
    lines = [{**line, **dict.fromkeys(missing)} for line in record_to_json(base)["lines"]]
    root = _valid_root(_lenient(base, lines=lines))
    elements = {"unit": "P_8A", "quantity": "P_8B", "unit_net_price": "P_9A"}
    for row, line in zip(root.xpath("fa:Fa/fa:FaWiersz", namespaces=NS), base.lines, strict=True):
        tags = [etree.QName(e).localname for e in row]
        for field, tag in elements.items():
            assert (tag in tags) is (field not in missing), (field, tags)
        assert row.xpath("string(fa:P_11)", namespaces=NS) == str(line.net_value)
        assert tags.index("P_7") < tags.index("P_11") < tags.index("P_12")


# ============================================================== .editorconfig

UNSET_KEYS = ("charset", "end_of_line", "insert_final_newline", "trim_trailing_whitespace")


def _editorconfig(path: Path) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    """Minimal EditorConfig reader: (preamble pairs, {section: pairs}), keys lower-cased."""
    preamble: dict[str, str] = {}
    sections: dict[str, dict[str, str]] = {}
    current = preamble
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = sections.setdefault(line[1:-1], {})
            continue
        key, _, value = line.partition("=")
        current[key.strip().lower()] = value.strip().lower()
    return preamble, sections


@pytest.mark.parametrize("directory", [XSD_DIR, OFFICIAL_DIR], ids=["xsd", "official"])
def test_nested_editorconfig_unsets_the_repository_rules(directory: Path) -> None:
    path = directory / ".editorconfig"
    assert path.is_file()
    preamble, sections = _editorconfig(path)
    assert "root" not in preamble  # must inherit the repository's file, then override it
    assert list(sections) == ["*"]
    assert sections["*"] == dict.fromkeys(UNSET_KEYS, "unset")


@pytest.mark.parametrize("directory", [XSD_DIR, OFFICIAL_DIR], ids=["xsd", "official"])
def test_editorconfig_directories_hold_the_vendored_files(directory: Path) -> None:
    others = [p for p in directory.iterdir() if p.name != ".editorconfig"]
    assert others
    assert len(list(directory.rglob(".editorconfig"))) == 1  # no deeper overrides
