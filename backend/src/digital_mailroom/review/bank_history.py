"""Compare an invoice account with the accounts people approved for its seller.

The history is the seller's earlier invoices (same NIP) that a person approved
(`APPROVED` or `EXPORTED` with `reviewed_at` set). Three outcomes:

- the account is one of them: no finding;
- the seller has approved accounts and this one is not among them: `bank_account_changed`,
  a failed finding that sends the invoice to review (the classic invoice fraud);
- the seller has none yet: `new_supplier_account`, a passed finding that only informs and
  never blocks automatic approval.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from digital_mailroom.db.models import Document, invoice_seller_nip
from digital_mailroom.domain.document import DocType
from digital_mailroom.domain.rules.bank_account import is_valid_nrb
from digital_mailroom.domain.rules.nip import is_valid_nip
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.pipeline.contracts import (
    BANK_ACCOUNT_CHANGED,
    NEW_SUPPLIER_ACCOUNT,
    Finding,
)

ACCOUNT_FIELD = "payment.bank_account"


async def approved_seller_accounts(
    session: AsyncSession, seller_nip: str, *, exclude: uuid.UUID
) -> list[str]:
    """Valid accounts of the seller's human-approved invoices, sorted, without `exclude`."""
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
    return [value for value in rows if is_valid_nrb(value)]


async def invoice_account_warning(
    session: AsyncSession, invoice: Invoice, *, exclude: uuid.UUID
) -> Finding | None:
    """The account finding of `invoice` (module docstring), or None."""
    current = invoice.payment.bank_account
    seller_nip = invoice.seller.nip
    if current is None or not is_valid_nrb(current) or not is_valid_nip(seller_nip):
        return None  # The existing invoice rules handle absent and malformed values.
    confirmed = await approved_seller_accounts(session, seller_nip, exclude=exclude)
    if not confirmed:
        return Finding(
            code=NEW_SUPPLIER_ACCOUNT,
            passed=True,
            field=ACCOUNT_FIELD,
            params={"account": current},
        )
    if current in confirmed:
        return None
    return Finding(
        code=BANK_ACCOUNT_CHANGED,
        passed=False,
        field=ACCOUNT_FIELD,
        params={"account": current, "known_accounts": ",".join(confirmed)},
    )
