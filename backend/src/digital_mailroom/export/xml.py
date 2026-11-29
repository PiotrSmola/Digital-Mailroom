"""XML export of approved invoices, in the schema `docs/export-xml.xsd`.

A simple schema of this project (namespace `NAMESPACE`), not KSeF FA(3): one `Invoice`
element per approved invoice, in the export order (`export.data`), with the same data as
the `Invoice` model. Amounts and quantities are decimal strings with a dot as stored,
dates ISO 8601, optional values left out when absent. The root carries the format
version and the date range; there is no generation timestamp, so the same data always
gives the same bytes.

    <InvoiceExport xmlns="urn:digital-mailroom:invoice-export:1" version="1"
                   dateFrom="2026-03-01" dateTo="2026-03-31" count="1">
      <Invoice documentId="...">
        <Number>FV/1/2026</Number>
        <IssueDate>2026-03-12</IssueDate>
        ...
      </Invoice>
    </InvoiceExport>
"""

import re
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Final

from lxml import etree

from digital_mailroom.domain.types.invoice import Invoice, Party
from digital_mailroom.export.data import ExportedInvoice, InvoiceExport, check_range, sort_invoices

NAMESPACE: Final = "urn:digital-mailroom:invoice-export:1"
FORMAT_VERSION: Final = "1"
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
    child.text = value.isoformat() if isinstance(value, date) else xml_text(str(value))


def _party(parent: etree._Element, name: str, party: Party) -> None:
    element = etree.SubElement(parent, _NS + name)
    _element(element, "Name", party.name)
    _element(element, "Nip", party.nip)
    _element(element, "AddressLine1", party.address_line1)
    _element(element, "AddressLine2", party.address_line2)
    _element(element, "CountryCode", party.country_code)


def _invoice(parent: etree._Element, item: ExportedInvoice) -> None:
    invoice: Invoice = item.invoice
    element = etree.SubElement(parent, _NS + "Invoice", documentId=str(item.document_id))
    _element(element, "Number", invoice.number)
    _element(element, "IssueDate", invoice.issue_date)
    _element(element, "SaleDate", invoice.sale_date)
    _element(element, "PlaceOfIssue", invoice.place_of_issue)
    _element(element, "Currency", invoice.currency)
    _party(element, "Seller", invoice.seller)
    _party(element, "Buyer", invoice.buyer)

    lines = etree.SubElement(element, _NS + "Lines")
    for line in invoice.lines:
        row = etree.SubElement(lines, _NS + "Line", position=str(line.position))
        _element(row, "Name", line.name)
        _element(row, "Unit", line.unit)
        _element(row, "Quantity", line.quantity)
        _element(row, "UnitNetPrice", line.unit_net_price)
        _element(row, "NetValue", line.net_value)
        _element(row, "VatRate", line.vat_rate.value)

    totals = etree.SubElement(element, _NS + "RateTotals")
    for total in invoice.rate_totals:
        row = etree.SubElement(totals, _NS + "RateTotal", rate=total.rate.value)
        _element(row, "Net", total.net)
        _element(row, "Vat", total.vat)

    _element(element, "TotalNet", invoice.total_net)
    _element(element, "TotalVat", invoice.total_vat)
    _element(element, "TotalGross", invoice.total_gross)

    payment = invoice.payment
    pay = etree.SubElement(element, _NS + "Payment")
    _element(pay, "DueDate", payment.due_date)
    _element(pay, "Form", payment.form.value if payment.form is not None else None)
    _element(pay, "BankAccount", payment.bank_account)
    _element(pay, "Paid", "true" if payment.paid else "false")
    _element(pay, "PaymentDate", payment.payment_date)

    _element(element, "ExemptionBasis", invoice.exemption_basis)


def render_xml(invoices: Sequence[ExportedInvoice], *, date_from: date, date_to: date) -> bytes:
    """The XML file of `invoices` (sorted into the export order first), UTF-8."""
    check_range(date_from, date_to)
    ordered = sort_invoices(invoices)
    root = etree.Element(
        _NS + "InvoiceExport",
        nsmap={None: NAMESPACE},
        version=FORMAT_VERSION,
        dateFrom=date_from.isoformat(),
        dateTo=date_to.isoformat(),
        count=str(len(ordered)),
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
