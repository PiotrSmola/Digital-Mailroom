"""Check an invoice's seller and account against the invoices approved before.

The history is every earlier invoice that was approved (`APPROVED` or `EXPORTED`, with
`final`), automatically or by a person: trust on first use. The first invoice of a
seller (by NIP) establishes its accounts; later ones are compared with them.

Findings (the validate stage and the corrected-data re-run of `review.actions` add them
to the rule findings):

- `new_supplier_account` (passed, informational): the seller has no approved invoice
  with an account yet. Never blocks automatic approval. Params: `account`.
- `bank_account_changed` (failed, `payment.bank_account`): the seller has approved
  accounts and this one is not among them (the classic invoice fraud). Params:
  `account`, `known_accounts` (comma-separated, sorted).
- `bank_account_other_seller` (failed, `payment.bank_account`): the account belongs to
  approved invoices of another NIP. Params: `account`, `known_nips`.
- `seller_name_other_nip` (failed, `seller.nip`): the seller's name, normalised
  (`seller_name_key`: case, diacritics, punctuation, whitespace and the variants of the
  Polish legal forms), is the name of approved invoices of another NIP (a known
  supplier impersonated under a new NIP). Params: `name`, `known_nips`.

Known gap: the history is what was approved before this invoice was validated. Two first
invoices of a new seller with different accounts validated at the same moment both pass
(`new_supplier_account`); the second one approved then makes the next invoice of either
account `bank_account_changed`.
"""

import re
import unicodedata
import uuid
from collections.abc import Sequence
from typing import Final

from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncSession

from digital_mailroom.db.models import Document, invoice_seller_nip
from digital_mailroom.domain.document import DocType
from digital_mailroom.domain.rules.bank_account import is_valid_nrb
from digital_mailroom.domain.rules.nip import is_valid_nip
from digital_mailroom.domain.status import DocumentStatus
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.pipeline.contracts import (
    BANK_ACCOUNT_CHANGED,
    BANK_ACCOUNT_OTHER_SELLER,
    NEW_SUPPLIER_ACCOUNT,
    SELLER_NAME_OTHER_NIP,
    Finding,
)

ACCOUNT_FIELD: Final = "payment.bank_account"
SELLER_NIP_FIELD: Final = "seller.nip"

# Spellings of the Polish legal forms (after `seller_name_key` folded case, diacritics
# and punctuation), longest first, and the one form each becomes.
_LEGAL_FORMS: Final = (
    (r"spolka z ograniczona odpowiedzialnoscia|sp ?z ?o ?o", "sp_z_o_o"),
    (r"prosta spolka akcyjna|p ?s ?a", "p_s_a"),
    (r"spolka komandytowo akcyjna|s ?k ?a|sp k ?a", "s_k_a"),
    (r"spolka akcyjna|s ?a", "s_a"),
    (r"spolka komandytowa|sp ?k", "sp_k"),
    (r"spolka jawna|sp ?j", "sp_j"),
    (r"spolka partnerska|sp ?p", "sp_p"),
    (r"spolka cywilna|s ?c", "s_c"),
)
_NOT_WORD: Final = re.compile(r"[\W_]+")
_LEGAL_FORM_PATTERNS: Final = tuple(
    (re.compile(rf"(?<= )(?:{spellings})(?= )"), form) for spellings, form in _LEGAL_FORMS
)


def seller_name_key(name: str) -> str:
    """`name` compared across invoices: case, diacritics (`ł` too), punctuation and
    whitespace folded, and the variants of a legal form made one ("Sp. z o.o.", "sp. z
    o. o.", "Spółka z ograniczoną odpowiedzialnością" are all `sp_z_o_o`)."""
    folded = unicodedata.normalize("NFKD", name.casefold().replace("ł", "l"))
    text = "".join(char for char in folded if not unicodedata.combining(char))
    words = _NOT_WORD.sub(" ", text).split()
    text = f" {' '.join(words)} "  # spaces around every word, for the patterns
    for pattern, form in _LEGAL_FORM_PATTERNS:
        text = pattern.sub(form, text)
    return " ".join(text.split())


def _approved_invoices() -> list[ColumnElement[bool]]:
    return [
        Document.doc_type == DocType.INVOICE,
        Document.status.in_((DocumentStatus.APPROVED, DocumentStatus.EXPORTED)),
        Document.final.is_not(None),
    ]


_ACCOUNT = Document.final["payment"]["bank_account"].astext
_SELLER_NAME = Document.final["seller"]["name"].astext


async def approved_seller_accounts(
    session: AsyncSession, seller_nip: str, *, exclude: uuid.UUID
) -> list[str]:
    """Valid accounts of the seller's approved invoices, sorted, without `exclude`."""
    rows = await session.scalars(
        select(_ACCOUNT)
        .where(
            Document.id != exclude,
            *_approved_invoices(),
            invoice_seller_nip() == seller_nip,
            _ACCOUNT.is_not(None),
        )
        .distinct()
        .order_by(_ACCOUNT)
    )
    return [value for value in rows if is_valid_nrb(value)]


async def _other_sellers_of_account(
    session: AsyncSession, account: str, seller_nip: str, *, exclude: uuid.UUID
) -> list[str]:
    nip = Document.final["seller"]["nip"].astext
    rows = await session.scalars(
        select(nip)
        .where(
            Document.id != exclude,
            *_approved_invoices(),
            account == _ACCOUNT,
            nip != seller_nip,
            nip.is_not(None),
        )
        .distinct()
        .order_by(nip)
    )
    return list(rows)


async def _other_sellers_of_name(
    session: AsyncSession, name: str, seller_nip: str, *, exclude: uuid.UUID
) -> list[str]:
    """NIPs other than `seller_nip` whose approved invoices carry `name` (by its key).

    Reads the distinct (NIP, name) pairs of the other sellers: one row per supplier
    name, not per invoice."""
    key = seller_name_key(name)
    if not key:
        return []
    nip = Document.final["seller"]["nip"].astext
    rows = await session.execute(
        select(nip, _SELLER_NAME)
        .where(
            Document.id != exclude,
            *_approved_invoices(),
            nip != seller_nip,
            nip.is_not(None),
            _SELLER_NAME.is_not(None),
        )
        .distinct()
    )
    return sorted({row[0] for row in rows if seller_name_key(row[1]) == key})


async def invoice_supplier_findings(
    session: AsyncSession, invoice: Invoice, *, exclude: uuid.UUID
) -> Sequence[Finding]:
    """The seller and account findings of `invoice` (module docstring), in that order:
    the account finding of its own history, `bank_account_other_seller`,
    `seller_name_other_nip`. Empty when nothing applies."""
    seller_nip = invoice.seller.nip
    if not is_valid_nip(seller_nip):
        return ()  # The NIP rule reports it; nothing to compare with.
    findings: list[Finding] = []
    current = invoice.payment.bank_account
    if current is not None and is_valid_nrb(current):
        confirmed = await approved_seller_accounts(session, seller_nip, exclude=exclude)
        if not confirmed:
            findings.append(
                Finding(
                    code=NEW_SUPPLIER_ACCOUNT,
                    passed=True,
                    field=ACCOUNT_FIELD,
                    params={"account": current},
                )
            )
        elif current not in confirmed:
            findings.append(
                Finding(
                    code=BANK_ACCOUNT_CHANGED,
                    passed=False,
                    field=ACCOUNT_FIELD,
                    params={"account": current, "known_accounts": ",".join(confirmed)},
                )
            )
        others = await _other_sellers_of_account(session, current, seller_nip, exclude=exclude)
        if others:
            findings.append(
                Finding(
                    code=BANK_ACCOUNT_OTHER_SELLER,
                    passed=False,
                    field=ACCOUNT_FIELD,
                    params={"account": current, "known_nips": ",".join(others)},
                )
            )
    namesakes = await _other_sellers_of_name(
        session, invoice.seller.name, seller_nip, exclude=exclude
    )
    if namesakes:
        findings.append(
            Finding(
                code=SELLER_NAME_OTHER_NIP,
                passed=False,
                field=SELLER_NIP_FIELD,
                params={"name": invoice.seller.name, "known_nips": ",".join(namesakes)},
            )
        )
    return findings
