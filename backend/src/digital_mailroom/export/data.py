"""Approved invoices received within the requested date range, in receipt order.

An invoice is exported as approved: `final` (what was approved, automatically or by a
person with corrections), falling back to `extracted` for a row approved before `final`
was written. Documents count once they are APPROVED or EXPORTED. The inclusive range
uses the intake reference date (Europe/Warsaw). Receipt time and document id fix the order.
"""

import dataclasses
import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any, Final

import pydantic
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from digital_mailroom.db.models import Document, StageRun, User
from digital_mailroom.domain.document import DocType
from digital_mailroom.domain.status import DocumentStatus, Stage, StageOutcome
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.log import get_logger

logger = get_logger(__name__)

# Statuses whose data has been approved.
APPROVED_STATUSES: Final = frozenset({DocumentStatus.APPROVED, DocumentStatus.EXPORTED})

# Old approved rows can lack approval metadata. Receipt time is stable across retries.
_LAST_VALIDATION = (
    select(func.max(StageRun.finished_at))
    .where(
        StageRun.document_id == Document.id,
        StageRun.stage == Stage.VALIDATE,
        StageRun.outcome == StageOutcome.OK,
    )
    .scalar_subquery()
)
APPROVAL_TIME = func.coalesce(Document.reviewed_at, _LAST_VALIDATION, Document.created_at).label(
    "approved_at"
)


@dataclasses.dataclass(frozen=True, slots=True)
class ExportedInvoice:
    """One approved invoice and the document it came from."""

    document_id: uuid.UUID
    invoice: Invoice
    received_date: date
    received_at: datetime
    approved_at: datetime
    approved_by: str | None = None

    @property
    def sort_key(self) -> tuple[datetime, uuid.UUID]:
        return self.received_at, self.document_id


@dataclasses.dataclass(frozen=True, slots=True)
class InvoiceExport:
    """The invoices of one export, and the documents left out: their data is not a valid
    `Invoice` (a bug or a hand-edited row), or, in the XML file only, it would break
    docs/export-xml.xsd (`export.xml.schema_checked`). Each is logged as
    `export_invoice_skipped` with the reason, never silently exported."""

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


def rfc3339(moment: datetime) -> str:
    """The one timestamp format of every export (CSV `approved_at`, XML `approved-at`, the
    webhook): RFC 3339 in UTC with milliseconds and `Z`, e.g. `2026-11-20T08:15:02.000Z`."""
    if moment.tzinfo is None:
        raise ValueError("an exported timestamp must be time-zone aware")
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def sort_invoices(invoices: Iterable[ExportedInvoice]) -> tuple[ExportedInvoice, ...]:
    """The export order (see the module docstring)."""
    return tuple(sorted(invoices, key=lambda item: item.sort_key))


def check_range(date_from: date, date_to: date) -> None:
    if date_from > date_to:
        raise ValueError(f"empty date range: {date_from} is after {date_to}")
    if (date_to - date_from).days > 366:
        raise ValueError("date range exceeds 366 days")


async def load_approved_invoices(
    session: AsyncSession, *, date_from: date, date_to: date
) -> InvoiceExport:
    """The approved invoices received from `date_from` to `date_to` (both inclusive)."""
    check_range(date_from, date_to)
    statement = (
        select(
            Document.id,
            Document.final,
            Document.extracted,
            Document.reference_date,
            Document.created_at,
            APPROVAL_TIME,
            User.email.label("approved_by"),
        )
        .outerjoin(User, User.id == Document.reviewer_id)
        .where(
            Document.doc_type == DocType.INVOICE,
            Document.status.in_(APPROVED_STATUSES),
            Document.reference_date.between(date_from, date_to),
        )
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
        invoices.append(
            ExportedInvoice(
                document_id=row.id,
                invoice=invoice,
                received_date=row.reference_date,
                received_at=row.created_at,
                approved_at=row.approved_at,
                approved_by=row.approved_by,
            )
        )
    return InvoiceExport(
        date_from=date_from,
        date_to=date_to,
        invoices=sort_invoices(invoices),
        skipped=tuple(skipped),
    )


def build_export(
    invoices: Sequence[ExportedInvoice], *, date_from: date, date_to: date
) -> InvoiceExport:
    """An export of invoices already in memory (tests, tools): those received in the range,
    in the export order."""
    check_range(date_from, date_to)
    chosen = (item for item in invoices if date_from <= item.received_date <= date_to)
    return InvoiceExport(date_from=date_from, date_to=date_to, invoices=sort_invoices(chosen))
