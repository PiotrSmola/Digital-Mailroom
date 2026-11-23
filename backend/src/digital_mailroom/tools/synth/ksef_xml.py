"""Render an invoice record as a KSeF FA(3) e-invoice (schema 1-0E).

The output follows the FA(3) reference bundle (FIELD_MAP.md): a plain domestic VAT
invoice in PLN, elements in XSD order, `Podmiot2/JST` and `GV` = 2, the full `Adnotacje`
block and, when the invoice states any payment detail, a `Platnosc` block. Every value is
printed from the record; nothing is computed here.

Optional values that are None leave their element out; an element is never written empty:
no place of issue -> no `P_1M`; no second address line -> no `AdresL2`; a line without
unit, quantity or unit price -> no `P_8A`, `P_8B`, `P_9A` (FA(3) needs none of them, and
`P_11` is always there); no exemption basis -> `P_19N` instead of `P_19` + `P_19A`. In
`Platnosc`: a paid invoice gets `Zaplacono` = 1 + `DataZaplaty`, no due date -> no
`TerminPlatnosci`, no form -> no `FormaPlatnosci`, no account -> no `RachunekBankowy`, and
a payment without any detail -> no `Platnosc` at all (official sample 26).

The renderer takes the lenient `Invoice`, which accepts values FA(3) cannot express (two
totals for one rate, dates outside the schema's range, amounts with more than 16 integer
digits, country codes outside the schema's list, a paid invoice without a payment date or
a payment date on an unpaid one, ...). It never returns such a document: duplicate rates,
rates without an FA(3) summary field and a paid state without its date (or the other way
round) raise `ValueError` up front, and every document is validated against the bundled
schema before it is returned, so anything else the schema refuses raises `ValueError`
with the validator's messages.

Pure and byte-deterministic: the creation timestamp comes from the issue date, never from
the clock, and the serialisation has no environment-dependent parts.
"""

from collections import Counter
from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Any, Final

from lxml import etree

from digital_mailroom.domain.types.invoice import Invoice, Party, Payment, RateTotal
from digital_mailroom.extraction.ksef import (
    FA3_FORM_CODE,
    FA3_FORM_VARIANT,
    FA3_NAMESPACE,
    FA3_SCHEMA_VERSION,
    FA3_SYSTEM_CODE,
    SUMMARY_NET_FIELDS,
    validate_fa3,
)

__all__ = ["SUMMARY_NET_FIELDS", "SYSTEM_INFO", "XML_DECLARATION", "render_ksef_xml"]

SYSTEM_INFO: Final = "Digital-Mailroom synth"
XML_DECLARATION: Final = b'<?xml version="1.0" encoding="UTF-8"?>\n'

# Plain-invoice flags (FIELD_MAP 3, 5.3, 5.4): 2 = "no", 1 = "yes / marker present".
_NO: Final = "2"
_MARKER: Final = "1"
_INVOICE_KIND: Final = "VAT"

# lxml is untyped; elements are `Any` and stay inside this module.
_Element = Any


def _node(parent: _Element, tag: str, attrib: Mapping[str, str] | None = None) -> _Element:
    return etree.SubElement(parent, f"{{{FA3_NAMESPACE}}}{tag}", attrib=dict(attrib or {}))


def _leaf(parent: _Element, tag: str, text: str | None) -> None:
    """A value element; left out when the value is None (never written empty)."""
    if text is not None:
        _node(parent, tag).text = text


def _number(value: Decimal) -> str:
    # Fixed-point notation: `str()` would print tiny values in exponent form (`1E-8`).
    return f"{value:f}"


def _optional_number(value: Decimal | None) -> str | None:
    return None if value is None else _number(value)


def _day(value: date) -> str:
    return value.isoformat()


def _header(root: _Element, record: Invoice) -> None:
    header = _node(root, "Naglowek")
    form = _node(
        header,
        "KodFormularza",
        {"kodSystemowy": FA3_SYSTEM_CODE, "wersjaSchemy": FA3_SCHEMA_VERSION},
    )
    form.text = FA3_FORM_CODE
    _leaf(header, "WariantFormularza", FA3_FORM_VARIANT)
    _leaf(header, "DataWytworzeniaFa", f"{_day(record.issue_date)}T09:00:00Z")
    _leaf(header, "SystemInfo", SYSTEM_INFO)


def _party_identity(parent: _Element, party: Party) -> None:
    identity = _node(parent, "DaneIdentyfikacyjne")
    _leaf(identity, "NIP", party.nip)
    _leaf(identity, "Nazwa", party.name)
    address = _node(parent, "Adres")
    _leaf(address, "KodKraju", party.country_code)
    _leaf(address, "AdresL1", party.address_line1)
    _leaf(address, "AdresL2", party.address_line2)


def _parties(root: _Element, record: Invoice) -> None:
    _party_identity(_node(root, "Podmiot1"), record.seller)
    buyer = _node(root, "Podmiot2")
    _party_identity(buyer, record.buyer)
    _leaf(buyer, "JST", _NO)
    _leaf(buyer, "GV", _NO)


def _summary_position(total: RateTotal) -> int:
    try:
        return SUMMARY_NET_FIELDS.index(total.rate.net_field)
    except ValueError:
        raise ValueError(
            f"rate {total.rate.value!r}: {total.rate.net_field} is not an FA(3) summary field"
        ) from None


def _check_rate_totals(totals: tuple[RateTotal, ...]) -> None:
    """FA(3) has one `P_13_x` / `P_14_x` pair per rate: refuse what it cannot express."""
    for total in totals:
        _summary_position(total)
    counts = Counter(total.rate for total in totals)
    repeated = sorted(rate.value for rate, count in counts.items() if count > 1)
    if repeated:
        raise ValueError(
            "rate_totals lists a rate more than once (FA(3) has one summary field per rate): "
            + ", ".join(repr(rate) for rate in repeated)
        )


def _rate_totals(fa: _Element, totals: tuple[RateTotal, ...]) -> None:
    # Driven only by `net_field` / `vat_field`: no VAT element when `vat_field` is None.
    for total in sorted(totals, key=_summary_position):
        _leaf(fa, total.rate.net_field, _number(total.net))
        vat_field = total.rate.vat_field
        if vat_field is not None:
            _leaf(fa, vat_field, _number(total.vat))


def _annotations(fa: _Element, record: Invoice) -> None:
    notes = _node(fa, "Adnotacje")
    for flag in ("P_16", "P_17", "P_18", "P_18A"):
        _leaf(notes, flag, _NO)
    exemption = _node(notes, "Zwolnienie")
    if record.exemption_basis is not None:
        _leaf(exemption, "P_19", _MARKER)
        _leaf(exemption, "P_19A", record.exemption_basis)
    else:
        _leaf(exemption, "P_19N", _MARKER)
    _leaf(_node(notes, "NoweSrodkiTransportu"), "P_22N", _MARKER)
    _leaf(notes, "P_23", _NO)
    _leaf(_node(notes, "PMarzy"), "P_PMarzyN", _MARKER)


def _lines(fa: _Element, record: Invoice) -> None:
    for line in record.lines:
        row = _node(fa, "FaWiersz")
        _leaf(row, "NrWierszaFa", str(line.position))
        _leaf(row, "P_7", line.name)
        _leaf(row, "P_8A", line.unit)
        _leaf(row, "P_8B", _optional_number(line.quantity))
        _leaf(row, "P_9A", _optional_number(line.unit_net_price))
        _leaf(row, "P_11", _number(line.net_value))
        _leaf(row, "P_12", line.vat_rate.value)


def _check_payment(payment: Payment) -> None:
    """FA(3) writes a payment date only as `Zaplacono` = 1 + `DataZaplaty`, both required."""
    if payment.paid and payment.payment_date is None:
        raise ValueError("a paid invoice needs a payment date (FA(3) Zaplacono + DataZaplaty)")
    if not payment.paid and payment.payment_date is not None:
        raise ValueError(
            "a payment date needs a paid invoice (FA(3) has DataZaplaty only with Zaplacono)"
        )


def _payment(fa: _Element, record: Invoice) -> None:
    # Children in XSD order (FIELD_MAP 7); every one is optional, and a `Platnosc`
    # without any of them is left out rather than written empty.
    payment = record.payment
    if not (
        payment.paid
        or payment.due_date is not None
        or payment.form is not None
        or payment.bank_account is not None
    ):
        return
    block = _node(fa, "Platnosc")
    if payment.paid and payment.payment_date is not None:
        _leaf(block, "Zaplacono", _MARKER)
        _leaf(block, "DataZaplaty", _day(payment.payment_date))
    if payment.due_date is not None:
        _leaf(_node(block, "TerminPlatnosci"), "Termin", _day(payment.due_date))
    if payment.form is not None:
        _leaf(block, "FormaPlatnosci", payment.form.value)
    if payment.bank_account is not None:
        _leaf(_node(block, "RachunekBankowy"), "NrRB", payment.bank_account)


def _invoice_body(root: _Element, record: Invoice) -> None:
    fa = _node(root, "Fa")
    _leaf(fa, "KodWaluty", record.currency)
    _leaf(fa, "P_1", _day(record.issue_date))
    _leaf(fa, "P_1M", record.place_of_issue)
    _leaf(fa, "P_2", record.number)
    if record.sale_date != record.issue_date:
        _leaf(fa, "P_6", _day(record.sale_date))
    _rate_totals(fa, record.rate_totals)
    _leaf(fa, "P_15", _number(record.total_gross))
    _annotations(fa, record)
    _leaf(fa, "RodzajFaktury", _INVOICE_KIND)
    _lines(fa, record)
    _payment(fa, record)


def render_ksef_xml(record: Invoice) -> bytes:
    """The invoice as a UTF-8 FA(3) document (default namespace, XSD element order).

    Takes any `Invoice` (usually an `InvoiceRecord`); it prints the values as they are and
    does not check that they add up. Raises `ValueError` when FA(3) cannot express the
    invoice (see the module docstring); the message names the problem.
    """
    _check_rate_totals(record.rate_totals)
    _check_payment(record.payment)
    root = etree.Element(f"{{{FA3_NAMESPACE}}}Faktura", nsmap={None: FA3_NAMESPACE})
    _header(root, record)
    _parties(root, record)
    _invoice_body(root, record)
    body: bytes = etree.tostring(root, encoding="UTF-8", xml_declaration=False, pretty_print=True)
    xml = XML_DECLARATION + body
    problems = validate_fa3(xml)
    if problems:
        raise ValueError(
            f"invoice {record.number!r} cannot be written as a valid FA(3) document: "
            + "; ".join(problems)
        )
    return xml
