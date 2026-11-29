"""UTF-8 REST API export of approved invoices, as defined by docs/export-xml.xsd."""

import re
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Final

from lxml import etree

from digital_mailroom.domain.types.invoice import Invoice, Party
from digital_mailroom.export.data import ExportedInvoice, InvoiceExport, check_range, sort_invoices

NAMESPACE: Final = "urn:digital-mailroom:export:invoices:1"
MEDIA_TYPE: Final = "application/xml"

_NS: Final = f"{{{NAMESPACE}}}"
# Characters XML 1.0 cannot hold (valid UTF-8 text has no surrogates).
_NOT_XML_CHAR: Final = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
REPLACEMENT_CHARACTER: Final = "\ufffd"


def xml_text(value: str) -> str:
    """`value` with every character XML 1.0 cannot hold (control characters other than
    tab, line feed and carriage return; U+FFFE, U+FFFF) replaced by U+FFFD, so one stray
    character in a document never breaks the whole export."""
    return _NOT_XML_CHAR.sub(REPLACEMENT_CHARACTER, value)


def _element(parent: etree._Element, name: str, value: str | Decimal | date | None) -> None:
    """Append `<name>value</name>`; nothing for an absent value."""
    if value is None:
        return
    child = etree.SubElement(parent, _NS + name)
    if isinstance(value, Decimal):
        child.text = format(value, "f")
    else:
        child.text = value.isoformat() if isinstance(value, date) else xml_text(str(value))


def _party(parent: etree._Element, name: str, party: Party) -> None:
    element = etree.SubElement(parent, _NS + name)
    _element(element, "name", party.name)
    _element(element, "nip", party.nip)
    _element(element, "address_line1", party.address_line1)
    _element(element, "address_line2", party.address_line2)
    _element(element, "country_code", party.country_code)


def _invoice(parent: etree._Element, item: ExportedInvoice) -> None:
    invoice: Invoice = item.invoice
    element = etree.SubElement(
        parent,
        _NS + "invoice",
        attrib={
            "document-id": str(item.document_id),
            "received-date": item.received_date.isoformat(),
            "approved-at": item.approved_at.isoformat(),
        },
    )
    if item.approved_by is not None:
        element.set("approved-by", xml_text(item.approved_by))
    _element(element, "number", invoice.number)
    _element(element, "issue_date", invoice.issue_date)
    _element(element, "sale_date", invoice.sale_date)
    _element(element, "place_of_issue", invoice.place_of_issue)
    _element(element, "currency", invoice.currency)
    _party(element, "seller", invoice.seller)
    _party(element, "buyer", invoice.buyer)

    lines = etree.SubElement(element, _NS + "lines")
    for line in invoice.lines:
        row = etree.SubElement(lines, _NS + "line")
        _element(row, "position", str(line.position))
        _element(row, "name", line.name)
        _element(row, "unit", line.unit)
        _element(row, "quantity", line.quantity)
        _element(row, "unit_net_price", line.unit_net_price)
        _element(row, "net_value", line.net_value)
        _element(row, "vat_rate", line.vat_rate.value)

    totals = etree.SubElement(element, _NS + "rate_totals")
    for total in invoice.rate_totals:
        row = etree.SubElement(totals, _NS + "rate_total")
        _element(row, "rate", total.rate.value)
        _element(row, "net", total.net)
        _element(row, "vat", total.vat)

    _element(element, "total_net", invoice.total_net)
    _element(element, "total_vat", invoice.total_vat)
    _element(element, "total_gross", invoice.total_gross)

    payment = invoice.payment
    pay = etree.SubElement(element, _NS + "payment")
    _element(pay, "due_date", payment.due_date)
    _element(pay, "form", payment.form.value if payment.form is not None else None)
    _element(pay, "bank_account", payment.bank_account)
    _element(pay, "paid", "true" if payment.paid else "false")
    _element(pay, "payment_date", payment.payment_date)

    _element(element, "exemption_basis", invoice.exemption_basis)


def render_xml(invoices: Sequence[ExportedInvoice], *, date_from: date, date_to: date) -> bytes:
    """The XML file of `invoices` (sorted into the export order first), UTF-8."""
    check_range(date_from, date_to)
    ordered = sort_invoices(invoices)
    root = etree.Element(
        _NS + "invoices",
        nsmap={None: NAMESPACE},
        attrib={"from": date_from.isoformat(), "to": date_to.isoformat()},
    )
    for item in ordered:
        _invoice(root, item)
    document: bytes = etree.tostring(
        root, xml_declaration=True, encoding="UTF-8", pretty_print=True
    )
    return document


def export_xml(export: InvoiceExport) -> bytes:
    """The XML file of an export (`export.data.load_approved_invoices`)."""
    return render_xml(export.invoices, date_from=export.date_from, date_to=export.date_to)
