"""Compare an invoice account with accounts confirmed by human approval for its seller."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from digital_mailroom.db.models import Document, invoice_seller_nip
from digital_mailroom.domain.document import DocType
from digital_mailroom.domain.rules.bank_account import is_valid_nrb
from digital_mailroom.domain.rules.nip import is_valid_nip
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.pipeline.contracts import NEW_BANK_ACCOUNT, Finding


async def invoice_account_warning(
    session: AsyncSession, invoice: Invoice, *, exclude: uuid.UUID
) -> Finding | None:
    current = invoice.payment.bank_account
    seller_nip = invoice.seller.nip
    if current is None or not is_valid_nrb(current) or not is_valid_nip(seller_nip):
        return None  # The existing invoice rules handle absent and malformed values.

    account = Document.final["payment"]["bank_account"].astext
    rows = await session.scalars(
        select(account)
        .where(
            Document.id != exclude,
            Document.doc_type == DocType.INVOICE,
            Document.status.in_((DocumentStatus.APPROVED, DocumentStatus.EXPORTED)),
            Document.reviewed_at.is_not(None),
            invoice_seller_nip() == seller_nip,
            account.is_not(None),
        )
        .distinct()
        .order_by(account)
    )
    confirmed = [value for value in rows if is_valid_nrb(value)]
    if current in confirmed:
        return None
    return Finding(
        code=NEW_BANK_ACCOUNT,
        passed=False,
        field="payment.bank_account",
        params={"account": current, "known_accounts": ",".join(confirmed)},
    )
