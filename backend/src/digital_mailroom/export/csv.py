"""RFC 4180 export in the format defined by the REST API contract.

One row per approved invoice, UTF-8 without a BOM, comma-separated fields and
CRLF line endings. Dates are `YYYY-MM-DD`; `approved_at` is RFC 3339 in UTC with
milliseconds (`export.data.rfc3339`), as in the XML and the webhook. User-supplied text
beginning with a formula prefix is escaped.
"""

import csv
import io
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Final

from digital_mailroom.domain.types.invoice import VatRate
from digital_mailroom.export.data import ExportedInvoice, InvoiceExport, rfc3339, sort_invoices

MEDIA_TYPE: Final = "text/csv; charset=utf-8"

COLUMNS: Final[tuple[str, ...]] = (
    "document_id",
    "received_date",
    "number",
    "issue_date",
    "sale_date",
    "seller_name",
    "seller_nip",
    "buyer_nip",
    "net_23",
    "vat_23",
    "net_8",
    "vat_8",
    "net_5",
    "vat_5",
    "net_0",
    "net_zw",
    "total_net",
    "total_vat",
    "total_gross",
    "currency",
    "due_date",
    "payment_form",
    "bank_account",
    "paid",
    "approved_at",
    "approved_by",
)

FORMULA_PREFIXES: Final = ("=", "+", "-", "@", "\t", "\r")


def neutralise(value: str) -> str:
    """Prevent a spreadsheet from treating this text cell as a formula."""
    return "'" + value if value.startswith(FORMULA_PREFIXES) else value


def _cell(value: str | Decimal | date | bool | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    return neutralise(value)


def _row(item: ExportedInvoice) -> list[str]:
    invoice = item.invoice
    payment = invoice.payment
    amounts: dict[tuple[str, str], Decimal] = {}
    for total in invoice.rate_totals:
        for name, amount in (("net", total.net), ("vat", total.vat)):
            key = (total.rate.value, name)
            amounts[key] = amounts.get(key, Decimal(0)) + amount
    values = (
        str(item.document_id),
        item.received_date,
        invoice.number,
        invoice.issue_date,
        invoice.sale_date,
        invoice.seller.name,
        invoice.seller.nip,
        invoice.buyer.nip,
        amounts.get(("23", "net")),
        amounts.get(("23", "vat")),
        amounts.get(("8", "net")),
        amounts.get(("8", "vat")),
        amounts.get(("5", "net")),
        amounts.get(("5", "vat")),
        amounts.get((VatRate.RATE_0.value, "net")),
        amounts.get((VatRate.EXEMPT.value, "net")),
        invoice.total_net,
        invoice.total_vat,
        invoice.total_gross,
        invoice.currency,
        payment.due_date,
        payment.form.value if payment.form is not None else None,
        payment.bank_account,
        payment.paid,
        rfc3339(item.approved_at),
        item.approved_by,
    )
    return [_cell(value) for value in values]


def render_csv(invoices: Sequence[ExportedInvoice]) -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(COLUMNS)
    writer.writerows(_row(item) for item in sort_invoices(invoices))
    return buffer.getvalue().encode("utf-8")


def export_csv(export: InvoiceExport) -> bytes:
    return render_csv(export.invoices)
