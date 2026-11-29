"""Invoice rules beyond "does it add up" (`consistency`): is it ours, is it plausible now,
have we seen it before.

- `buyer_organization`: the buyer's NIP is the organisation's (`ORGANIZATION_NIP`); an
  invoice for somebody else does not belong in our books;
- `seller_not_buyer`: the seller's NIP is neither the buyer's nor the organisation's; a
  reading that put the buyer's NIP (printed in the same document) in the seller's place
  would otherwise pass every checksum;
- `issue_date`: the issue date is not after the reference date (the intake date in
  Europe/Warsaw; rules never read the clock, tests and the evaluation pass a fixed date);
- `duplicate`: no other (not rejected) invoice has the same seller NIP and number. The
  pipeline looks the others up (`DocumentLookups.invoice_duplicates`) and passes their
  ids in, so this module stays pure.

Problems follow the shape of `consistency.Problem`: a stable `code` (`InvoiceRule`), a
stable `kind` (`InvoiceRuleKind`), a `field` path into the invoice, an English message
for logs and string `params` for UI texts.
"""

import dataclasses
import uuid
from collections.abc import Mapping, Sequence
from datetime import date
from enum import StrEnum

from digital_mailroom.domain.organization import ORGANIZATION_NIP
from digital_mailroom.domain.rules.nip import normalize_nip
from digital_mailroom.domain.types.invoice import Invoice


class InvoiceRule(StrEnum):
    """Codes of the invoice rules (stable: stored in rule results)."""

    BUYER_ORGANIZATION = "buyer_organization"
    SELLER_NOT_BUYER = "seller_not_buyer"
    ISSUE_DATE = "issue_date"
    DUPLICATE = "duplicate"


class InvoiceRuleKind(StrEnum):
    NOT_ORGANIZATION = "not_organization"
    SAME_AS_BUYER = "same_as_buyer"
    ORGANIZATION_SELLER = "organization_seller"
    AFTER_REFERENCE_DATE = "after_reference_date"
    ALREADY_RECEIVED = "already_received"


@dataclasses.dataclass(frozen=True, slots=True)
class InvoiceProblem:
    code: InvoiceRule
    kind: InvoiceRuleKind
    field: str
    message: str
    params: Mapping[str, str] = dataclasses.field(default_factory=dict)

    def __str__(self) -> str:
        return f"{self.code.value}: {self.message}"


def buyer_problems(
    invoice: Invoice, *, organization_nip: str = ORGANIZATION_NIP
) -> list[InvoiceProblem]:
    nip = normalize_nip(invoice.buyer.nip)
    if nip == normalize_nip(organization_nip):
        return []
    return [
        InvoiceProblem(
            InvoiceRule.BUYER_ORGANIZATION,
            InvoiceRuleKind.NOT_ORGANIZATION,
            "buyer.nip",
            f"buyer NIP {nip} is not the organisation's NIP {organization_nip}",
            {"nip": nip, "expected": organization_nip},
        )
    ]


def seller_problems(
    invoice: Invoice, *, organization_nip: str = ORGANIZATION_NIP
) -> list[InvoiceProblem]:
    nip = normalize_nip(invoice.seller.nip)
    if nip == normalize_nip(invoice.buyer.nip):
        kind, message = InvoiceRuleKind.SAME_AS_BUYER, f"seller NIP {nip} is the buyer's NIP"
    elif nip == normalize_nip(organization_nip):
        kind = InvoiceRuleKind.ORGANIZATION_SELLER
        message = f"seller NIP {nip} is the organisation's NIP"
    else:
        return []
    return [InvoiceProblem(InvoiceRule.SELLER_NOT_BUYER, kind, "seller.nip", message, {"nip": nip})]


def issue_date_problems(invoice: Invoice, *, reference_date: date) -> list[InvoiceProblem]:
    if invoice.issue_date <= reference_date:
        return []
    return [
        InvoiceProblem(
            InvoiceRule.ISSUE_DATE,
            InvoiceRuleKind.AFTER_REFERENCE_DATE,
            "issue_date",
            f"issue date {invoice.issue_date} is after the reference date {reference_date}",
            {
                "issue_date": invoice.issue_date.isoformat(),
                "reference_date": reference_date.isoformat(),
            },
        )
    ]


def duplicate_problems(
    invoice: Invoice, *, duplicates: Sequence[uuid.UUID]
) -> list[InvoiceProblem]:
    if not duplicates:
        return []
    ids = sorted(str(document_id) for document_id in duplicates)
    return [
        InvoiceProblem(
            InvoiceRule.DUPLICATE,
            InvoiceRuleKind.ALREADY_RECEIVED,
            "number",
            f"invoice {invoice.number} of seller {invoice.seller.nip} was already received "
            f"({len(ids)} other document(s))",
            {
                "number": invoice.number,
                "seller_nip": invoice.seller.nip,
                "document_ids": ",".join(ids),
            },
        )
    ]


def invoice_rule_problems(
    invoice: Invoice,
    *,
    reference_date: date,
    duplicates: Sequence[uuid.UUID] = (),
    organization_nip: str = ORGANIZATION_NIP,
) -> list[InvoiceProblem]:
    """Every invoice-rule problem, in `InvoiceRule` order (empty when all rules pass)."""
    return [
        *buyer_problems(invoice, organization_nip=organization_nip),
        *seller_problems(invoice, organization_nip=organization_nip),
        *issue_date_problems(invoice, reference_date=reference_date),
        *duplicate_problems(invoice, duplicates=duplicates),
    ]
