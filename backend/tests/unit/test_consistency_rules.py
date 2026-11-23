"""`consistency_problems`: codes, params and the tolerance used by the pipeline rules."""

from decimal import Decimal
from typing import Any

import pytest

from digital_mailroom.domain.rules.consistency import (
    DEFAULT_TOLERANCE,
    ConsistencyCheck,
    ProblemKind,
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
    assert (problem.kind, problem.field) == (ProblemKind.GROSS_MISMATCH, "total_gross")
    assert problem.params == {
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
    assert (problem.kind, problem.field) == (ProblemKind.VAT_MISMATCH, "rate_totals[0].vat")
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


def test_line_net_tolerance_is_one_grosz_by_default() -> None:
    data = _clean()
    line = data["lines"][0]
    exact = line["net_value"]
    line["net_value"] = _shift(exact, "0.01")
    data["rate_totals"][0]["net"] = _shift(data["rate_totals"][0]["net"], "0.01")
    data["total_net"] = _shift(data["total_net"], "0.01")
    data["total_gross"] = _shift(data["total_gross"], "0.01")
    assert consistency_problems(_invoice(data)) == []
    line["net_value"] = _shift(exact, "0.02")
    problems = consistency_problems(_invoice(data))
    assert [(p.code, p.kind, p.field) for p in problems] == [
        (ConsistencyCheck.LINE_NET_VALUE, ProblemKind.MISMATCH, "lines[0].net_value")
    ]
    assert problems[0].params["value"] == _shift(exact, "0.02")
    line["net_value"] = _shift(exact, "-0.02")
    assert [p.code for p in consistency_problems(_invoice(data))] == [
        ConsistencyCheck.LINE_NET_VALUE,
        ConsistencyCheck.RATE_TOTALS,  # the rate's net is now 0.03 off its lines
    ]


def test_lines_without_quantity_or_price_skip_the_line_check() -> None:
    data = _clean()
    data["lines"][0]["quantity"] = None
    data["lines"][1]["unit_net_price"] = None
    data["lines"][1]["unit"] = None
    data["lines"][0]["net_value"] = _shift(data["lines"][0]["net_value"], "5")
    codes = [p.code for p in consistency_problems(_invoice(data))]
    assert ConsistencyCheck.LINE_NET_VALUE not in codes
    assert ConsistencyCheck.RATE_TOTALS in codes  # the per-rate sum still sees it


def test_a_free_line_with_zero_unit_price_is_consistent() -> None:
    data = _clean()
    gift = data["lines"][0] | {"position": len(data["lines"]) + 1, "name": "Gratis"}
    gift |= {"quantity": "1", "unit_net_price": "0", "net_value": "0.00"}
    data["lines"].append(gift)
    invoice = _invoice(data)
    assert str(invoice.lines[-1].unit_net_price) == "0.00"
    assert consistency_problems(invoice, tolerance=Decimal(0)) == []


def _two_rates() -> dict[str, Any]:
    data = _clean()
    first = data["lines"][0]
    first["vat_rate"] = "8"
    nets = {"23": Decimal(0), "8": Decimal(0)}
    for line in data["lines"]:
        nets[line["vat_rate"]] += Decimal(line["net_value"])
    data["rate_totals"] = [
        {
            "rate": rate,
            "net": str(net),
            "vat": str((net * int(rate) / 100).quantize(Decimal("0.01"), rounding="ROUND_HALF_UP")),
        }
        for rate, net in nets.items()
    ]
    net = sum(Decimal(t["net"]) for t in data["rate_totals"])
    vat = sum(Decimal(t["vat"]) for t in data["rate_totals"])
    data["total_net"], data["total_vat"], data["total_gross"] = str(net), str(vat), str(net + vat)
    assert consistency_problems(_invoice(data), tolerance=Decimal(0)) == []
    return data


def test_rate_totals_in_any_order_and_rows_of_zeros_are_fine() -> None:
    data = _two_rates()
    data["rate_totals"].reverse()
    assert consistency_problems(_invoice(data), tolerance=Decimal(0)) == []
    # Some systems print a row for every rate; zeros for a rate without lines add nothing.
    data["rate_totals"] += [
        {"rate": "5", "net": "0.00", "vat": "0.00"},
        {"rate": "zw", "net": "0", "vat": "0"},
    ]
    assert consistency_problems(_invoice(data), tolerance=Decimal(0)) == []


def test_rate_totals_kinds_and_fields() -> None:
    data = _two_rates()
    rows = data["rate_totals"]  # [23, 8]
    data["rate_totals"] = [
        rows[0],
        {"rate": "5", "net": "10.00", "vat": "0.50"},  # a rate no line has
        rows[0],  # listed twice
        rows[1] | {"vat": _shift(rows[1]["vat"], "0.50")},
    ]
    problems = [p for p in consistency_problems(_invoice(data)) if p.code.value == "rate_totals"]
    assert [(p.kind, p.field, dict(p.params)) for p in problems] == [
        (
            ProblemKind.UNEXPECTED_RATE,
            "rate_totals[1]",
            {"rate": "5", "net": "10.00", "vat": "0.50"},
        ),
        (ProblemKind.DUPLICATE_RATE, "rate_totals[2]", {"rate": "23"}),
        (
            ProblemKind.VAT_MISMATCH,
            "rate_totals[3].vat",
            {"rate": "8", "value": _shift(rows[1]["vat"], "0.50"), "expected": rows[1]["vat"]},
        ),
    ]
    data["rate_totals"] = [rows[1]]
    (missing,) = [p for p in consistency_problems(_invoice(data)) if p.code.value == "rate_totals"]
    assert (missing.kind, missing.field) == (ProblemKind.MISSING_RATE, "rate_totals")
    assert missing.params == {"rate": "23", "expected": rows[0]["net"]}
    # A row of zeros for a rate that has lines is not ignored: its net is wrong.
    data["rate_totals"] = [rows[1], {"rate": "23", "net": "0.00", "vat": "0.00"}]
    kinds = [p.kind for p in consistency_problems(_invoice(data)) if p.code.value == "rate_totals"]
    assert kinds == [ProblemKind.NET_MISMATCH]  # its VAT matches its (wrong) net


def test_totals_kinds_and_fields() -> None:
    data = _clean()
    data["total_net"] = _shift(data["total_net"], "1")
    data["total_vat"] = _shift(data["total_vat"], "1")
    problems = consistency_problems(_invoice(data))
    assert [(p.kind, p.field) for p in problems] == [
        (ProblemKind.NET_MISMATCH, "total_net"),
        (ProblemKind.VAT_MISMATCH, "total_vat"),
        (ProblemKind.GROSS_MISMATCH, "total_gross"),
    ]
    assert all(p.code is ConsistencyCheck.TOTALS for p in problems)


def test_a_paid_invoice_needs_no_due_date_or_account() -> None:
    data = _clean()
    data["payment"] = {"form": "6", "paid": True, "payment_date": data["issue_date"]}
    assert consistency_problems(_invoice(data)) == []
    # Paid: an earlier due date does not matter any more.
    data["payment"] |= {"due_date": "2000-01-01"}
    assert consistency_problems(_invoice(data)) == []
    # A printed account is still checked when paid.
    data["payment"] |= {"bank_account": "61109010140000071219812873"}
    problems = consistency_problems(_invoice(data))
    assert [(p.code, p.kind, p.field) for p in problems] == [
        (ConsistencyCheck.BANK_ACCOUNT, ProblemKind.CHECKSUM, "payment.bank_account"),
    ]
    data["payment"]["paid"] = False
    problems = consistency_problems(_invoice(data))
    assert [(p.code, p.kind, p.field) for p in problems] == [
        (ConsistencyCheck.DUE_DATE, ProblemKind.BEFORE_ISSUE_DATE, "payment.due_date"),
        (ConsistencyCheck.PAYMENT, ProblemKind.DATE_WITHOUT_PAID, "payment.paid"),
        (ConsistencyCheck.BANK_ACCOUNT, ProblemKind.CHECKSUM, "payment.bank_account"),
    ]


def test_paid_and_payment_date_go_together() -> None:
    data = _clean()
    data["payment"] |= {"paid": True, "payment_date": None}
    (problem,) = consistency_problems(_invoice(data))
    assert (problem.code, problem.kind, problem.field) == (
        ConsistencyCheck.PAYMENT,
        ProblemKind.PAID_WITHOUT_DATE,
        "payment.payment_date",
    )
    assert problem.params == {}
    data["payment"] |= {"paid": False, "payment_date": data["issue_date"]}
    (problem,) = consistency_problems(_invoice(data))
    assert (problem.code, problem.kind, problem.field) == (
        ConsistencyCheck.PAYMENT,
        ProblemKind.DATE_WITHOUT_PAID,
        "payment.paid",
    )
    assert problem.params == {"payment_date": data["issue_date"]}
    data["payment"] |= {"paid": True}
    assert consistency_problems(_invoice(data)) == []


def test_absent_payment_details_are_not_problems() -> None:
    data = _clean()
    data["payment"] = {}
    assert consistency_problems(_invoice(data)) == []
    data["payment"] = {"form": "6"}  # an unpaid transfer still needs an account
    (problem,) = consistency_problems(_invoice(data))
    assert (problem.code, problem.kind) == (ConsistencyCheck.BANK_ACCOUNT, ProblemKind.MISSING)
    data["payment"] = {"form": "1"}  # cash: no account needed
    assert consistency_problems(_invoice(data)) == []
