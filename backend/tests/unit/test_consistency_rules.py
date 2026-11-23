"""`consistency_problems`: codes, params and the tolerance used by the pipeline rules."""

from decimal import Decimal
from typing import Any

import pytest

from digital_mailroom.domain.rules.consistency import (
    DEFAULT_TOLERANCE,
    ConsistencyCheck,
    consistency_problems,
)
from digital_mailroom.domain.types.invoice import Invoice, VatRate
from digital_mailroom.tools.synth.records import generate_invoice_records


def _clean() -> dict[str, Any]:
    record = next(
        r
        for r in generate_invoice_records(seed=5, count=50)
        if len(r.lines) >= 2 and {line.vat_rate for line in r.lines} == {VatRate.RATE_23}
    )
    data = record.model_dump(mode="json")
    del data["defects"]
    return data


def _invoice(data: dict[str, Any]) -> Invoice:
    return Invoice.model_validate(data)


def _shift(value: str, cents: str) -> str:
    return str(Decimal(value) + Decimal(cents))


def test_generated_records_have_no_problems_at_any_tolerance() -> None:
    for record in generate_invoice_records(seed=6, count=40):
        assert consistency_problems(record, tolerance=Decimal(0)) == []
        assert consistency_problems(record) == []
    assert Decimal("0.01") == DEFAULT_TOLERANCE


def test_gross_one_grosz_off_passes_by_default_but_not_exactly() -> None:
    # Official MF sample 1: P_15 = 2051 against a computed 2050.99.
    data = _clean()
    data["total_gross"] = _shift(data["total_gross"], "0.01")
    invoice = _invoice(data)
    assert consistency_problems(invoice) == []
    (problem,) = consistency_problems(invoice, tolerance=Decimal(0))
    assert problem.code is ConsistencyCheck.TOTALS
    assert problem.params == {
        "field": "total_gross",
        "value": data["total_gross"],
        "expected": _shift(data["total_gross"], "-0.01"),
    }
    assert str(problem).startswith("totals: total_gross ")
    data["total_gross"] = _shift(data["total_gross"], "0.01")  # 2 grosze off
    assert [p.code for p in consistency_problems(_invoice(data))] == [ConsistencyCheck.TOTALS]


def test_rate_vat_tolerance_is_per_line_of_the_rate() -> None:
    data = _clean()
    lines = len(data["lines"])
    (total,) = data["rate_totals"]
    off = Decimal("0.01") * lines
    total["vat"] = _shift(total["vat"], str(off))
    data["total_vat"] = _shift(data["total_vat"], str(off))
    data["total_gross"] = _shift(data["total_gross"], str(off))
    assert consistency_problems(_invoice(data)) == []
    total["vat"] = _shift(total["vat"], "0.01")
    data["total_vat"] = _shift(data["total_vat"], "0.01")
    data["total_gross"] = _shift(data["total_gross"], "0.01")
    (problem,) = consistency_problems(_invoice(data))
    assert problem.code is ConsistencyCheck.RATE_TOTALS
    assert problem.params["field"] == "vat"
    assert problem.params["rate"] == total["rate"]


def test_codes_cover_dates_identifiers_and_structure() -> None:
    data = _clean()
    data["lines"][0]["position"] = 7
    data["payment"]["due_date"] = "2000-01-01"
    data["seller"]["nip"] = "5252248482"
    data["buyer"]["nip"] = "5832741093"
    data["payment"]["bank_account"] = None
    data["exemption_basis"] = "art. 43 ust. 1 pkt 37 ustawy o VAT"
    data["rate_totals"] = data["rate_totals"] + data["rate_totals"]
    codes = [problem.code for problem in consistency_problems(_invoice(data))]
    assert ConsistencyCheck.LINE_POSITIONS in codes
    assert ConsistencyCheck.DUE_DATE in codes
    assert ConsistencyCheck.SELLER_NIP in codes
    assert ConsistencyCheck.BUYER_NIP in codes
    assert ConsistencyCheck.BANK_ACCOUNT in codes
    assert ConsistencyCheck.EXEMPTION_BASIS in codes
    assert ConsistencyCheck.RATE_TOTALS in codes
    assert ConsistencyCheck.TOTALS in codes
    for problem in consistency_problems(_invoice(data)):
        assert all(isinstance(v, str) for v in problem.params.values())


@pytest.mark.parametrize("tolerance", [Decimal(-1), Decimal("NaN")])
def test_bad_tolerance_is_refused(tolerance: Decimal) -> None:
    with pytest.raises(ValueError, match="tolerance"):
        consistency_problems(_invoice(_clean()), tolerance=tolerance)
