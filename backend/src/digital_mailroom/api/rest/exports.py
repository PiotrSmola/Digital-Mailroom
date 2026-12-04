"""Download approved invoices for a received-date range.

Invoices that cannot be exported (data that is not a valid `Invoice`, or, in the XML
file, data that would break docs/export-xml.xsd, e.g. repeated line positions) are left
out and logged; the response says how many in `X-Export-Skipped`.
"""

from collections.abc import Callable
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Query, Response, status

from digital_mailroom.api.deps import CurrentUserDep, SessionDep
from digital_mailroom.api.errors import ApiError, ErrorCode
from digital_mailroom.db.models import Department
from digital_mailroom.export.csv import export_csv
from digital_mailroom.export.data import InvoiceExport, check_range, load_approved_invoices
from digital_mailroom.export.xml import export_xml, schema_checked

router = APIRouter(prefix="/exports", tags=["exports"])

# Response header: the number of approved invoices in the range left out of the file.
SKIPPED_HEADER = "X-Export-Skipped"

type DateFrom = Annotated[date, Query(alias="from")]
type DateTo = Annotated[date, Query(alias="to")]


async def _download(
    user: CurrentUserDep,
    session: SessionDep,
    date_from: date,
    date_to: date,
    *,
    render: Callable[[InvoiceExport], bytes],
    extension: str,
    media_type: str,
    check: Callable[[InvoiceExport], InvoiceExport] = lambda export: export,
) -> Response:
    if not user.is_admin and user.department != Department.ACCOUNTING.value:
        raise ApiError(status.HTTP_403_FORBIDDEN, ErrorCode.FORBIDDEN)
    try:
        check_range(date_from, date_to)
    except ValueError:
        raise ApiError(
            status.HTTP_422_UNPROCESSABLE_CONTENT, ErrorCode.INVALID_DATE_RANGE
        ) from None
    invoices = check(await load_approved_invoices(session, date_from=date_from, date_to=date_to))
    filename = f"invoices-{date_from.isoformat()}-{date_to.isoformat()}.{extension}"
    return Response(
        render(invoices),
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            SKIPPED_HEADER: str(len(invoices.skipped)),
        },
    )


@router.get("/invoices.csv", response_class=Response, summary="Approved invoices as CSV")
async def invoices_csv(
    user: CurrentUserDep, session: SessionDep, date_from: DateFrom, date_to: DateTo
) -> Response:
    return await _download(
        user, session, date_from, date_to, render=export_csv, extension="csv", media_type="text/csv"
    )


@router.get("/invoices.xml", response_class=Response, summary="Approved invoices as XML")
async def invoices_xml(
    user: CurrentUserDep, session: SessionDep, date_from: DateFrom, date_to: DateTo
) -> Response:
    return await _download(
        user,
        session,
        date_from,
        date_to,
        render=export_xml,
        extension="xml",
        media_type="application/xml",
        check=schema_checked,
    )
