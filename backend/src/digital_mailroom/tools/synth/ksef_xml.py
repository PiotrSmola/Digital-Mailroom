"""Render an invoice record as a KSeF FA(3) e-invoice (schema 1-0E).

The output follows the FA(3) reference bundle (FIELD_MAP.md): a plain domestic VAT
invoice in PLN, elements in XSD order, `Podmiot2/JST` and `GV` = 2, the full `Adnotacje`
block and a bank-transfer `Platnosc`. Every value is printed from the record; nothing is
computed here.

Pure and byte-deterministic: the creation timestamp comes from the issue date, never from
the clock, and the serialisation has no environment-dependent parts.
"""

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Any, Final

from lxml import etree

from digital_mailroom.domain.types.invoice import Invoice, Party, RateTotal
from digital_mailroom.extraction.ksef import FA3_NAMESPACE, FA3_SCHEMA_VERSION

SYSTEM_INFO: Final = "Digital-Mailroom synth"
XML_DECLARATION: Final = b'<?xml version="1.0" encoding="UTF-8"?>\n'

# Plain-invoice flags (FIELD_MAP 3, 5.3, 5.4): 2 = "no", 1 = "yes / marker present".
_NO: Final = "2"
_MARKER: Final = "1"
_INVOICE_KIND: Final = "VAT"

# Net-sum fields of `Fa` in XSD sequence order (FIELD_MAP 5, item 7); each `P_14_x` follows
# its `P_13_x`. The summary is ordered by this schema sequence rather than by `VatRate`'s
# declaration order, so any rate whose `net_field` is listed here renders in a valid order.
SUMMARY_NET_FIELDS: Final = (
    "P_13_1",
    "P_13_2",
    "P_13_3",
    "P_13_4",
    "P_13_5",
    "P_13_6_1",
    "P_13_6_2",
    "P_13_6_3",
    "P_13_7",
    "P_13_8",
    "P_13_9",
    "P_13_10",
    "P_13_11",
)

# lxml is untyped; elements are `Any` and stay inside this module.
_Element = Any


def _sub(
    parent: _Element, tag: str, text: str | None = None, attrib: Mapping[str, str] | None = None
) -> _Element:
    element = etree.SubElement(parent, f"{{{FA3_NAMESPACE}}}{tag}", attrib=dict(attrib or {}))
    if text is not None:
        element.text = text
    return element


def _number(value: Decimal) -> str:
    # Fixed-point notation: `str()` would print tiny values in exponent form (`1E-8`).
    return f"{value:f}"


def _day(value: date) -> str:
    return value.isoformat()


def _header(root: _Element, record: Invoice) -> None:
    header = _sub(root, "Naglowek")
    _sub(
        header,
        "KodFormularza",
        "FA",
        {"kodSystemowy": "FA (3)", "wersjaSchemy": FA3_SCHEMA_VERSION},
    )
    _sub(header, "WariantFormularza", "3")
    _sub(header, "DataWytworzeniaFa", f"{_day(record.issue_date)}T09:00:00Z")
    _sub(header, "SystemInfo", SYSTEM_INFO)


def _party_identity(parent: _Element, party: Party) -> None:
    identity = _sub(parent, "DaneIdentyfikacyjne")
    _sub(identity, "NIP", party.nip)
    _sub(identity, "Nazwa", party.name)
    address = _sub(parent, "Adres")
    _sub(address, "KodKraju", party.country_code)
    _sub(address, "AdresL1", party.address_line1)
    _sub(address, "AdresL2", party.address_line2)


def _parties(root: _Element, record: Invoice) -> None:
    _party_identity(_sub(root, "Podmiot1"), record.seller)
    buyer = _sub(root, "Podmiot2")
    _party_identity(buyer, record.buyer)
    _sub(buyer, "JST", _NO)
    _sub(buyer, "GV", _NO)


def _summary_position(total: RateTotal) -> int:
    try:
        return SUMMARY_NET_FIELDS.index(total.rate.net_field)
    except ValueError:
        raise ValueError(
            f"rate {total.rate.value!r}: {total.rate.net_field} is not an FA(3) summary field"
        ) from None


def _rate_totals(fa: _Element, totals: tuple[RateTotal, ...]) -> None:
    # Driven only by `net_field` / `vat_field`: no VAT element when `vat_field` is None.
    for total in sorted(totals, key=_summary_position):
        _sub(fa, total.rate.net_field, _number(total.net))
        vat_field = total.rate.vat_field
        if vat_field is not None:
            _sub(fa, vat_field, _number(total.vat))


def _annotations(fa: _Element, record: Invoice) -> None:
    notes = _sub(fa, "Adnotacje")
    for flag in ("P_16", "P_17", "P_18", "P_18A"):
        _sub(notes, flag, _NO)
    exemption = _sub(notes, "Zwolnienie")
    if record.exemption_basis is not None:
        _sub(exemption, "P_19", _MARKER)
        _sub(exemption, "P_19A", record.exemption_basis)
    else:
        _sub(exemption, "P_19N", _MARKER)
    _sub(_sub(notes, "NoweSrodkiTransportu"), "P_22N", _MARKER)
    _sub(notes, "P_23", _NO)
    _sub(_sub(notes, "PMarzy"), "P_PMarzyN", _MARKER)


def _lines(fa: _Element, record: Invoice) -> None:
    for line in record.lines:
        row = _sub(fa, "FaWiersz")
        _sub(row, "NrWierszaFa", str(line.position))
        _sub(row, "P_7", line.name)
        _sub(row, "P_8A", line.unit)
        _sub(row, "P_8B", _number(line.quantity))
        _sub(row, "P_9A", _number(line.unit_net_price))
        _sub(row, "P_11", _number(line.net_value))
        _sub(row, "P_12", line.vat_rate.value)


def _payment(fa: _Element, record: Invoice) -> None:
    payment = record.payment
    block = _sub(fa, "Platnosc")
    _sub(_sub(block, "TerminPlatnosci"), "Termin", _day(payment.due_date))
    _sub(block, "FormaPlatnosci", payment.form.value)
    if payment.bank_account is not None:
        _sub(_sub(block, "RachunekBankowy"), "NrRB", payment.bank_account)


def _invoice_body(root: _Element, record: Invoice) -> None:
    fa = _sub(root, "Fa")
    _sub(fa, "KodWaluty", record.currency)
    _sub(fa, "P_1", _day(record.issue_date))
    _sub(fa, "P_1M", record.place_of_issue)
    _sub(fa, "P_2", record.number)
    if record.sale_date != record.issue_date:
        _sub(fa, "P_6", _day(record.sale_date))
    _rate_totals(fa, record.rate_totals)
    _sub(fa, "P_15", _number(record.total_gross))
    _annotations(fa, record)
    _sub(fa, "RodzajFaktury", _INVOICE_KIND)
    _lines(fa, record)
    _payment(fa, record)


def render_ksef_xml(record: Invoice) -> bytes:
    """The invoice as a UTF-8 FA(3) document (default namespace, XSD element order).

    Takes any `Invoice` (usually an `InvoiceRecord`); it prints the values as they are and
    does not check that they add up.
    """
    root = etree.Element(f"{{{FA3_NAMESPACE}}}Faktura", nsmap={None: FA3_NAMESPACE})
    _header(root, record)
    _parties(root, record)
    _invoice_body(root, record)
    body: bytes = etree.tostring(root, encoding="UTF-8", xml_declaration=False, pretty_print=True)
    return XML_DECLARATION + body
