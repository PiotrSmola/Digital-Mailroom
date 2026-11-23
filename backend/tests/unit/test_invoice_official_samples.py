"""The lenient `Invoice` holds real, legally valid invoices: the official MF FA(3) samples.

A small test-only mapper turns the in-scope samples (plain domestic VAT invoices in PLN:
1, 9, 24, 25, 26) into `Invoice` data. They omit what FA(3) and art. 106e allow to be
absent (sample 1 is paid and has no due date or account, 24 and 25 have lines without unit,
quantity or price, 26 has no payment block and one-line addresses), and the consistency
rules at the default 1-grosz tolerance report nothing for them: sample 1's gross, 1 grosz
off the computed sum, is within the tolerance. The stage-2 KSeF parser will do this mapping
for real; this mapper only covers the elements the five samples use.
"""

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from digital_mailroom.domain.rules.consistency import (
    ConsistencyCheck,
    ProblemKind,
    consistency_problems,
)
from digital_mailroom.domain.types.invoice import Invoice, PaymentForm, VatRate
from digital_mailroom.extraction.ksef import FA3_NAMESPACE, parse_fa3

OFFICIAL_DIR = Path(__file__).parents[1] / "fixtures/ksef/official"
IN_SCOPE = (1, 9, 24, 25, 26)
NS = {"fa": FA3_NAMESPACE}


def _text(node: Any, path: str) -> str | None:
    value = node.findtext(path, namespaces=NS)
    return None if value is None else str(value)


def _party(node: Any) -> dict[str, Any]:
    return {
        "name": _text(node, "fa:DaneIdentyfikacyjne/fa:Nazwa"),
        "nip": _text(node, "fa:DaneIdentyfikacyjne/fa:NIP"),
        "address_line1": _text(node, "fa:Adres/fa:AdresL1"),
        "address_line2": _text(node, "fa:Adres/fa:AdresL2"),
        "country_code": _text(node, "fa:Adres/fa:KodKraju"),
    }


def _payment(fa: Any) -> dict[str, Any]:
    block = fa.find("fa:Platnosc", NS)
    if block is None:
        return {}
    return {
        "due_date": _text(block, "fa:TerminPlatnosci/fa:Termin"),
        "form": _text(block, "fa:FormaPlatnosci"),
        "bank_account": _text(block, "fa:RachunekBankowy/fa:NrRB"),
        "paid": _text(block, "fa:Zaplacono") == "1",
        "payment_date": _text(block, "fa:DataZaplaty"),
    }


def sample_to_invoice_data(xml: bytes) -> dict[str, Any]:
    """`Invoice` data of an official sample: element texts as they are, no arithmetic
    except the overall net and VAT, which FA(3) does not carry (the sums of `P_13_x` and
    `P_14_x`). A sale date for a period (`OkresFa`) is its last day; none is the issue date.
    """
    root, problems = parse_fa3(xml)
    assert root is not None
    assert problems == []
    fa = root.find("fa:Fa", NS)
    rate_totals = []
    for rate in VatRate:
        net = _text(fa, f"fa:{rate.net_field}")
        if net is not None:
            vat = _text(fa, f"fa:{rate.vat_field}") if rate.vat_field else None
            rate_totals.append({"rate": rate.value, "net": net, "vat": vat or "0"})
    issue_date = _text(fa, "fa:P_1")
    return {
        "number": _text(fa, "fa:P_2"),
        "issue_date": issue_date,
        "sale_date": _text(fa, "fa:P_6") or _text(fa, "fa:OkresFa/fa:P_6_Do") or issue_date,
        "place_of_issue": _text(fa, "fa:P_1M"),
        "currency": _text(fa, "fa:KodWaluty"),
        "seller": _party(root.find("fa:Podmiot1", NS)),
        "buyer": _party(root.find("fa:Podmiot2", NS)),
        "lines": [
            {
                "position": int(_text(row, "fa:NrWierszaFa") or 0),
                "name": _text(row, "fa:P_7"),
                "unit": _text(row, "fa:P_8A"),
                "quantity": _text(row, "fa:P_8B"),
                "unit_net_price": _text(row, "fa:P_9A"),
                "net_value": _text(row, "fa:P_11"),
                "vat_rate": _text(row, "fa:P_12"),
            }
            for row in fa.iterfind("fa:FaWiersz", NS)
        ],
        "rate_totals": rate_totals,
        "total_net": str(sum((Decimal(t["net"]) for t in rate_totals), Decimal(0))),
        "total_vat": str(sum((Decimal(t["vat"]) for t in rate_totals), Decimal(0))),
        "total_gross": _text(fa, "fa:P_15"),
        "payment": _payment(fa),
        "exemption_basis": _text(fa, "fa:Adnotacje/fa:Zwolnienie/fa:P_19A"),
    }


def _sample(number: int) -> Invoice:
    xml = (OFFICIAL_DIR / f"FA_3_Przyklad_{number}.xml").read_bytes()
    return Invoice.model_validate(sample_to_invoice_data(xml))


@pytest.mark.parametrize("number", IN_SCOPE)
def test_in_scope_sample_is_a_valid_invoice_without_problems(number: int) -> None:
    invoice = _sample(number)
    assert invoice.currency == "PLN"
    assert consistency_problems(invoice) == []


def test_sample_1_is_paid_and_its_gross_is_one_grosz_off() -> None:
    invoice = _sample(1)
    payment = invoice.payment
    assert payment.paid
    assert str(payment.payment_date) == "2026-01-27"
    assert payment.form is PaymentForm.TRANSFER
    # A paid transfer: no account and no due date, and nothing to report about them.
    assert (payment.due_date, payment.bank_account) == (None, None)
    assert str(invoice.total_gross) == "2051.00"
    (problem,) = consistency_problems(invoice, tolerance=Decimal(0))
    assert (problem.code, problem.kind, problem.field) == (
        ConsistencyCheck.TOTALS,
        ProblemKind.GROSS_MISMATCH,
        "total_gross",
    )
    assert problem.params == {"value": "2051.00", "expected": "2050.99"}


def test_sample_9_has_an_exempt_line_with_its_basis() -> None:
    invoice = _sample(9)
    assert [t.rate for t in invoice.rate_totals] == [VatRate.RATE_23, VatRate.EXEMPT]
    assert invoice.exemption_basis == "art. 43 ust. 1 pkt 37 ustawy VAT"
    assert invoice.payment.bank_account == "73111111111111111111111111"
    assert consistency_problems(invoice, tolerance=Decimal(0)) == []


@pytest.mark.parametrize("number", [24, 25])
def test_utility_bill_lines_have_no_unit_quantity_or_price(number: int) -> None:
    invoice = _sample(number)
    for line in invoice.lines:
        assert (line.unit, line.quantity, line.unit_net_price) == (None, None, None)
    assert [str(line.net_value) for line in invoice.lines] == ["18.00", "25.60"]
    assert consistency_problems(invoice, tolerance=Decimal(0)) == []


def test_sample_26_has_no_payment_details_and_one_line_addresses() -> None:
    invoice = _sample(26)
    assert invoice.payment.model_dump() == {
        "due_date": None,
        "form": None,
        "bank_account": None,
        "paid": False,
        "payment_date": None,
    }
    assert invoice.seller.address_line2 is None
    assert invoice.buyer.address_line1 == "Akacjowa 1, 00-001 Warszawa"
    assert str(invoice.total_gross) == "31.50"
    assert consistency_problems(invoice, tolerance=Decimal(0)) == []


def test_the_rules_still_see_a_real_mistake_in_a_sample() -> None:
    data = sample_to_invoice_data((OFFICIAL_DIR / "FA_3_Przyklad_9.xml").read_bytes())
    data["payment"]["bank_account"] = "73111111111111111111111112"
    data["lines"][0]["net_value"] = "2000.02"
    problems = consistency_problems(Invoice.model_validate(data))
    assert [(p.code, p.kind, p.field) for p in problems] == [
        (ConsistencyCheck.LINE_NET_VALUE, ProblemKind.MISMATCH, "lines[0].net_value"),
        (ConsistencyCheck.RATE_TOTALS, ProblemKind.NET_MISMATCH, "rate_totals[0].net"),
        (ConsistencyCheck.BANK_ACCOUNT, ProblemKind.CHECKSUM, "payment.bank_account"),
    ]
