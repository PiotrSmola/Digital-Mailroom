"""The invoices an export contains: approved, of one issue-date range, in a fixed order.

An invoice is exported as approved: `final` (what was approved, automatically or by a
person with corrections), falling back to `extracted` for a row approved before `final`
was written. Documents count once they are APPROVED or EXPORTED; the range is inclusive
and applies to the invoice's issue date (`issue_date`), the date accounting books by.

Order (the files are deterministic: the same data gives the same bytes): issue date,
invoice number, seller NIP, document id.
"""

import dataclasses
import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import Any, Final

import pydantic
from sqlalchemy import cast, func, literal, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from digital_mailroom.db.models import Document
from digital_mailroom.domain.document import DocType
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.log import get_logger

logger = get_logger(__name__)

# Statuses whose data has been approved.
APPROVED_STATUSES: Final = frozenset({DocumentStatus.APPROVED, DocumentStatus.EXPORTED})


@dataclasses.dataclass(frozen=True, slots=True)
class ExportedInvoice:
    """One approved invoice and the document it came from."""

    document_id: uuid.UUID
    invoice: Invoice

    @property
    def sort_key(self) -> tuple[date, str, str, str]:
        invoice = self.invoice
        return (invoice.issue_date, invoice.number, invoice.seller.nip, str(self.document_id))


@dataclasses.dataclass(frozen=True, slots=True)
class InvoiceExport:
    """The invoices of one export, and the documents left out because their data is not
    a valid `Invoice` (a bug or a hand-edited row; logged, never silently exported)."""

    date_from: date
    date_to: date
    invoices: tuple[ExportedInvoice, ...]
    skipped: tuple[uuid.UUID, ...] = ()


class InvalidInvoiceData(ValueError):
    """A document's approved data is not a valid `Invoice`."""


def approved_data(final: Mapping[str, Any] | None, extracted: Mapping[str, Any] | None) -> Invoice:
    """The approved invoice of a document: `final`, else `extracted`.

    Raises InvalidInvoiceData when there is none or it does not validate.
    """
    data = final if final is not None else extracted
    if data is None:
        raise InvalidInvoiceData("the document has no extracted or final data")
    try:
        return Invoice.model_validate(data)
    except pydantic.ValidationError as exc:
        raise InvalidInvoiceData(
            f"the approved data is not a valid invoice ({exc.error_count()} errors)"
        ) from None


def sort_invoices(invoices: Iterable[ExportedInvoice]) -> tuple[ExportedInvoice, ...]:
    """The export order (see the module docstring)."""
    return tuple(sorted(invoices, key=lambda item: item.sort_key))


def check_range(date_from: date, date_to: date) -> None:
    if date_from > date_to:
        raise ValueError(f"empty date range: {date_from} is after {date_to}")


async def load_approved_invoices(
    session: AsyncSession, *, date_from: date, date_to: date
) -> InvoiceExport:
    """The approved invoices issued from `date_from` to `date_to` (both inclusive)."""
    check_range(date_from, date_to)
    # A Python None written explicitly is stored as JSON `null`, not SQL NULL: treat both
    # as "no data", so `extracted` stands in for a cleared `final`.
    json_null = cast(literal("null"), JSONB)
    data = func.coalesce(
        func.nullif(Document.final, json_null),
        func.nullif(Document.extracted, json_null),
        type_=JSONB,
    )
    issue_date = data["issue_date"].astext
    # ISO dates compare like strings, so the range needs no cast (which would raise on a
    # malformed value instead of leaving that document out).
    statement = (
        select(Document.id, Document.final, Document.extracted)
        .where(
            Document.doc_type == DocType.INVOICE,
            Document.status.in_(APPROVED_STATUSES),
            issue_date >= date_from.isoformat(),
            issue_date <= date_to.isoformat(),
        )
        .order_by(issue_date, Document.id)
    )
    invoices: list[ExportedInvoice] = []
    skipped: list[uuid.UUID] = []
    for row in (await session.execute(statement)).all():
        try:
            invoice = approved_data(row.final, row.extracted)
        except InvalidInvoiceData as exc:
            logger.warning("export_invoice_skipped", document_id=str(row.id), reason=str(exc))
            skipped.append(row.id)
            continue
        # The stored text matched the range; the parsed date has the last word.
        if date_from <= invoice.issue_date <= date_to:
            invoices.append(ExportedInvoice(document_id=row.id, invoice=invoice))
    return InvoiceExport(
        date_from=date_from,
        date_to=date_to,
        invoices=sort_invoices(invoices),
        skipped=tuple(skipped),
    )


def build_export(
    invoices: Sequence[ExportedInvoice], *, date_from: date, date_to: date
) -> InvoiceExport:
    """An export of invoices already in memory (tests, tools): those issued in the range,
    in the export order."""
    check_range(date_from, date_to)
    chosen = (item for item in invoices if date_from <= item.invoice.issue_date <= date_to)
    return InvoiceExport(date_from=date_from, date_to=date_to, invoices=sort_invoices(chosen))
