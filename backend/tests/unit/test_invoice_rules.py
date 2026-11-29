"""Invoice rules beyond consistency: buyer is the organisation, issue date, duplicate."""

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


def test_seller_matching_the_configured_organisation_even_with_a_different_buyer() -> None:
    invoice = _invoice()
    problems = invoice_rule_problems(
        invoice, reference_date=REFERENCE, organization_nip="PL 999-999-99-99"
    )
    assert [(p.code, p.kind, p.field) for p in problems] == [
        (InvoiceRule.BUYER_ORGANIZATION, InvoiceRuleKind.NOT_ORGANIZATION, "buyer.nip"),
        (InvoiceRule.EXTERNAL_SELLER, InvoiceRuleKind.SELLER_IS_ORGANIZATION, "seller.nip"),
    ]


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
        | {"buyer": dict(invoice.buyer.model_dump(), nip=invoice.seller.nip)}
    )
    problems = invoice_rule_problems(other, reference_date=REFERENCE, duplicates=[uuid.uuid4()])
    assert [p.code for p in problems] == list(InvoiceRule)
