"""Invoice rules beyond consistency: buyer is the organisation, the seller is another
party, issue date, duplicate."""

import re
import uuid
from datetime import date
from pathlib import Path

from digital_mailroom.domain.organization import ORGANIZATION_NIP
from digital_mailroom.domain.rules.invoice import (
    InvoiceRule,
    InvoiceRuleKind,
    invoice_rule_problems,
)
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.extraction.ksef import Extracted, KsefXmlExtractor

SAMPLE = Path(__file__).parents[1] / "fixtures/ksef/official/FA_3_Przyklad_26.xml"
REFERENCE = date(2026, 11, 23)


def _invoice(**changes: object) -> Invoice:
    # Without its deposit settlement (`Rozliczenie`), an unsupported variant on its own.
    xml = re.sub(rb"<Rozliczenie>.*</Rozliczenie>", b"", SAMPLE.read_bytes())
    result = KsefXmlExtractor().extract(xml)
    assert isinstance(result, Extracted)
    data = result.invoice.model_dump(mode="json")
    buyer = dict(data["buyer"], nip=ORGANIZATION_NIP)
    data.update(buyer=buyer)
    data.update(changes)
    return Invoice.model_validate(data)


def test_our_invoice_passes_every_rule() -> None:
    assert invoice_rule_problems(_invoice(), reference_date=REFERENCE) == []


def test_issue_date_on_the_reference_date_passes() -> None:
    invoice = _invoice(issue_date="2026-11-23", sale_date="2026-11-23")
    assert invoice_rule_problems(invoice, reference_date=REFERENCE) == []


def test_buyer_other_than_the_organisation() -> None:
    invoice = _invoice()
    other = Invoice.model_validate(
        invoice.model_dump(mode="json")
        | {"buyer": dict(invoice.buyer.model_dump(), nip="2222222222")}
    )
    (problem,) = invoice_rule_problems(other, reference_date=REFERENCE)
    assert (problem.code, problem.kind, problem.field) == (
        InvoiceRule.BUYER_ORGANIZATION,
        InvoiceRuleKind.NOT_ORGANIZATION,
        "buyer.nip",
    )
    assert problem.params == {"nip": "2222222222", "expected": ORGANIZATION_NIP}


def test_issue_date_after_the_reference_date() -> None:
    invoice = _invoice(issue_date="2026-11-24", sale_date="2026-11-24")
    (problem,) = invoice_rule_problems(invoice, reference_date=REFERENCE)
    assert (problem.code, problem.kind, problem.field) == (
        InvoiceRule.ISSUE_DATE,
        InvoiceRuleKind.AFTER_REFERENCE_DATE,
        "issue_date",
    )
    assert problem.params == {"issue_date": "2026-11-24", "reference_date": "2026-11-23"}


def test_duplicate_names_the_other_documents_in_a_stable_order() -> None:
    first, second = sorted([uuid.uuid4(), uuid.uuid4()], key=str)
    (problem,) = invoice_rule_problems(
        _invoice(), reference_date=REFERENCE, duplicates=[second, first]
    )
    assert (problem.code, problem.kind, problem.field) == (
        InvoiceRule.DUPLICATE,
        InvoiceRuleKind.ALREADY_RECEIVED,
        "number",
    )
    assert problem.params == {
        "number": "FA/2026/02/999",
        "seller_nip": "9999999999",
        "document_ids": f"{first},{second}",
    }


def test_problems_come_in_rule_order() -> None:
    invoice = _invoice(issue_date="2027-01-01", sale_date="2027-01-01")
    other = Invoice.model_validate(
        invoice.model_dump(mode="json")
        | {
            "buyer": dict(invoice.buyer.model_dump(), nip="2222222222"),
            "seller": dict(invoice.seller.model_dump(), nip="2222222222"),
        }
    )
    problems = invoice_rule_problems(other, reference_date=REFERENCE, duplicates=[uuid.uuid4()])
    assert [p.code for p in problems] == list(InvoiceRule)


def _with_seller_nip(nip: str) -> Invoice:
    invoice = _invoice()
    return Invoice.model_validate(
        invoice.model_dump(mode="json") | {"seller": dict(invoice.seller.model_dump(), nip=nip)}
    )


def test_seller_with_the_buyers_nip() -> None:
    # The buyer's NIP is printed in the same document: read into the seller's place, it
    # passes every checksum, so a rule of its own catches it.
    (problem,) = invoice_rule_problems(_with_seller_nip(ORGANIZATION_NIP), reference_date=REFERENCE)
    assert (problem.code, problem.kind, problem.field) == (
        InvoiceRule.SELLER_NOT_BUYER,
        InvoiceRuleKind.SAME_AS_BUYER,
        "seller.nip",
    )
    assert problem.params == {"nip": ORGANIZATION_NIP}


def test_seller_with_the_organisations_nip() -> None:
    invoice = _with_seller_nip(ORGANIZATION_NIP)
    other = Invoice.model_validate(
        invoice.model_dump(mode="json")
        | {"buyer": dict(invoice.buyer.model_dump(), nip="2222222222")}
    )
    problems = invoice_rule_problems(other, reference_date=REFERENCE)
    seller = [p for p in problems if p.code is InvoiceRule.SELLER_NOT_BUYER]
    assert [(p.kind, p.field) for p in seller] == [
        (InvoiceRuleKind.ORGANIZATION_SELLER, "seller.nip")
    ]
