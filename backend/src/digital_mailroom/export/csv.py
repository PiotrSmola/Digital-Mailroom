"""CSV export of approved invoices: one row per invoice line, for a spreadsheet.

Format (stable; a change of the column set is a new format version):

- UTF-8 with a byte order mark, `;` as the separator, CRLF line ends, fields quoted only
  when needed (RFC 4180 quoting with `"`). Polish Excel opens it with a double click: it
  needs the BOM to read UTF-8 and uses `;` because `,` is its decimal separator.
- First row: the column names below. Then one row per invoice line, invoices in the export
  order (`export.data`), lines in document order. The invoice columns repeat on every line
  of the invoice.
- Amounts and quantities are decimal strings with a dot (`1234.50`, `-12.00`, `2.5`) as
  stored, never reformatted; dates are ISO 8601 (`2026-03-12`); booleans `true`/`false`;
  an absent optional value is an empty field.

Columns:

    document_id            id of the document in Digital Mailroom (UUID)
    invoice_number         invoice number as printed (FA(3) P_2)
    issue_date             issue date (P_1)
    sale_date              date of sale or delivery (P_6)
    seller_name            seller's name
    seller_nip             seller's NIP, 10 digits
    buyer_name             buyer's name
    buyer_nip              buyer's NIP, 10 digits
    currency               always PLN
    line_position          line number, from 1
    line_name              name of the goods or service (P_7)
    line_unit              unit of measure (P_8A), may be empty
    line_quantity          quantity (P_8B), may be empty
    line_unit_net_price    unit net price (P_9A), may be empty
    line_net_value         net value of the line (P_11)
    line_vat_rate          VAT rate code: 23, 8, 5, 0 KR or zw (P_12)
    invoice_total_net      total net amount of the invoice
    invoice_total_vat      total VAT of the invoice
    invoice_total_gross    total gross amount of the invoice (P_15)
    payment_due_date       payment due date, may be empty
    payment_form           FA(3) payment form code 1-7 (6 = bank transfer), may be empty
    payment_bank_account   seller's bank account (NRB, 26 digits), may be empty
    paid                   true when the invoice states it is paid in full
    payment_date           date of the full payment, may be empty

CSV injection: a spreadsheet runs a field that starts with `=`, `+`, `-` or `@` (or a tab
or carriage return that precedes one) as a formula. Such a text field gets a leading `'`,
which the spreadsheet shows as text. Numbers are left alone: a field that is entirely a
decimal number (`-12.00`) is not a formula, and quoting it would turn it into text.
"""

import csv
import io
import re
from collections.abc import Iterator, Sequence
from datetime import date
from decimal import Decimal
from typing import Final

from digital_mailroom.export.data import ExportedInvoice, InvoiceExport, sort_invoices

BOM: Final = "\ufeff"
DELIMITER: Final = ";"
LINE_TERMINATOR: Final = "\r\n"
MEDIA_TYPE: Final = "text/csv; charset=utf-8"

COLUMNS: Final[tuple[str, ...]] = (
    "document_id",
    "invoice_number",
    "issue_date",
    "sale_date",
    "seller_name",
    "seller_nip",
    "buyer_name",
    "buyer_nip",
    "currency",
    "line_position",
    "line_name",
    "line_unit",
    "line_quantity",
    "line_unit_net_price",
    "line_net_value",
    "line_vat_rate",
    "invoice_total_net",
    "invoice_total_vat",
    "invoice_total_gross",
    "payment_due_date",
    "payment_form",
    "payment_bank_account",
    "paid",
    "payment_date",
)

# Characters that make a spreadsheet read a field as a formula (OWASP "CSV Injection").
FORMULA_PREFIXES: Final = ("=", "+", "-", "@", "\t", "\r")
_NUMBER: Final = re.compile(r"-?[0-9]+(\.[0-9]+)?")


def neutralise(value: str) -> str:
    """`value` safe from formula injection: a leading `'` when it could start a formula."""
    if value.startswith(FORMULA_PREFIXES) and not _NUMBER.fullmatch(value):
        return "'" + value
    return value


def _cell(value: str | int | Decimal | date | bool | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, date):
        return value.isoformat()
    return neutralise(str(value))


def _rows(item: ExportedInvoice) -> Iterator[list[str]]:
    invoice = item.invoice
    payment = invoice.payment
    for line in invoice.lines:
        values = (
            str(item.document_id),
            invoice.number,
            invoice.issue_date,
            invoice.sale_date,
            invoice.seller.name,
            invoice.seller.nip,
            invoice.buyer.name,
            invoice.buyer.nip,
            invoice.currency,
            line.position,
            line.name,
            line.unit,
            line.quantity,
            line.unit_net_price,
            line.net_value,
            line.vat_rate.value,
            invoice.total_net,
            invoice.total_vat,
            invoice.total_gross,
            payment.due_date,
            payment.form.value if payment.form is not None else None,
            payment.bank_account,
            payment.paid,
            payment.payment_date,
        )
        yield [_cell(value) for value in values]


def render_csv(invoices: Sequence[ExportedInvoice]) -> bytes:
    """The CSV file of `invoices` (sorted into the export order first)."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(
        buffer,
        delimiter=DELIMITER,
        quotechar='"',
        quoting=csv.QUOTE_MINIMAL,
        lineterminator=LINE_TERMINATOR,
    )
    writer.writerow(COLUMNS)
    for item in sort_invoices(invoices):
        writer.writerows(_rows(item))
    return (BOM + buffer.getvalue()).encode("utf-8")


def export_csv(export: InvoiceExport) -> bytes:
    """The CSV file of an export (`export.data.load_approved_invoices`)."""
    return render_csv(export.invoices)
