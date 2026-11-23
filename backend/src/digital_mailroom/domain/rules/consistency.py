"""Does an invoice add up? Cross-field checks on an `Invoice`, reported, never raised.

`consistency_problems` is shared by the synthetic generator (`InvoiceRecord` refuses any
problem it does not declare as a deliberate defect, with zero tolerance) and the invoice
rules of the pipeline (stage 2), which flag problems with the default 1-grosz tolerance:
real invoices, including an official MF sample, can be a grosz off.

Each problem carries a stable `code` (a `ConsistencyCheck` value, also used as the defect
name in the generator), an English message for logs and `params` (strings) for UI texts.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Final

from digital_mailroom.domain.rules.amounts import line_net_value, vat_for
from digital_mailroom.domain.rules.bank_account import is_valid_nrb
from digital_mailroom.domain.rules.nip import is_valid_nip
from digital_mailroom.domain.types.invoice import Invoice, PaymentForm, VatRate

DEFAULT_TOLERANCE: Final = Decimal("0.01")


class ConsistencyCheck(StrEnum):
    """Codes of the consistency checks (stable: stored in manifests and rule results)."""

    LINE_POSITIONS = "line_positions"
    LINE_NET_VALUE = "line_net_value"
    RATE_TOTALS = "rate_totals"
    TOTALS = "totals"
    DUE_DATE = "due_date"
    SELLER_NIP = "seller_nip"
    BUYER_NIP = "buyer_nip"
    BANK_ACCOUNT = "bank_account"
    EXEMPTION_BASIS = "exemption_basis"


@dataclass(frozen=True, slots=True)
class Problem:
    code: ConsistencyCheck
    message: str
    params: Mapping[str, str] = field(default_factory=dict)

    def __str__(self) -> str:
        return f"{self.code.value}: {self.message}"


def consistency_problems(
    invoice: Invoice, *, tolerance: Decimal = DEFAULT_TOLERANCE
) -> list[Problem]:
    """Every consistency problem of `invoice`, in a fixed order (empty when it adds up).

    Amount comparisons accept a difference up to `tolerance`; a rate's VAT accepts
    `tolerance` per line of that rate, because sellers may sum per-line VAT instead of
    computing it on the per-rate sum (art. 106e ust. 10). `Decimal(0)` means exact.

    - `line_positions`: positions are 1, 2, ... in order;
    - `line_net_value`: net value = quantity x unit net price (rounded half up);
    - `rate_totals`: one total per rate of the lines, in `VatRate` order; its net is the
      sum of the lines' net values, its VAT = net x rate;
    - `totals`: total net and VAT are the sums of the rate totals, gross = net + VAT;
    - `due_date`: not before the issue date;
    - `seller_nip`, `buyer_nip`: NIP checksums;
    - `bank_account`: a transfer names an account, and a given account passes mod 97;
    - `exemption_basis`: given exactly when a line is exempt (`zw`).
    """
    if not tolerance.is_finite() or tolerance < 0:
        raise ValueError(f"tolerance must be a non-negative number, got {tolerance!r}")
    problems: list[Problem] = []
    problems += _line_problems(invoice, tolerance)
    problems += _rate_total_problems(invoice, tolerance)
    problems += _total_problems(invoice, tolerance)
    problems += _date_and_identifier_problems(invoice)
    return problems


def _line_problems(invoice: Invoice, tolerance: Decimal) -> list[Problem]:
    problems: list[Problem] = []
    positions = [line.position for line in invoice.lines]
    if positions != list(range(1, len(invoice.lines) + 1)):
        problems.append(
            Problem(
                ConsistencyCheck.LINE_POSITIONS,
                f"positions {positions}",
                {"positions": ",".join(map(str, positions))},
            )
        )
    for line in invoice.lines:
        expected = line_net_value(line.quantity, line.unit_net_price)
        if abs(line.net_value - expected) > tolerance:
            problems.append(
                Problem(
                    ConsistencyCheck.LINE_NET_VALUE,
                    f"line {line.position} net {line.net_value} != {expected}",
                    {
                        "position": str(line.position),
                        "value": str(line.net_value),
                        "expected": str(expected),
                    },
                )
            )
    return problems


def _rate_total_problems(invoice: Invoice, tolerance: Decimal) -> list[Problem]:
    problems: list[Problem] = []
    expected_rates = [
        rate for rate in VatRate if any(line.vat_rate is rate for line in invoice.lines)
    ]
    declared_rates = [total.rate for total in invoice.rate_totals]
    if declared_rates != expected_rates:
        declared = ",".join(rate.value for rate in declared_rates)
        expected = ",".join(rate.value for rate in expected_rates)
        problems.append(
            Problem(
                ConsistencyCheck.RATE_TOTALS,
                f"rate totals for [{declared}], the lines need [{expected}] in this order",
                {"rates": declared, "expected": expected},
            )
        )
    for total in invoice.rate_totals:
        nets = [line.net_value for line in invoice.lines if line.vat_rate is total.rate]
        if not nets:
            continue  # reported above as an unexpected rate
        line_sum = sum(nets, Decimal("0.00"))
        if abs(total.net - line_sum) > tolerance:
            problems.append(
                Problem(
                    ConsistencyCheck.RATE_TOTALS,
                    f"rate {total.rate.value} net {total.net} != sum of lines {line_sum}",
                    {
                        "rate": total.rate.value,
                        "field": "net",
                        "value": str(total.net),
                        "expected": str(line_sum),
                    },
                )
            )
        expected_vat = vat_for(total.net, total.rate)
        if abs(total.vat - expected_vat) > tolerance * len(nets):
            problems.append(
                Problem(
                    ConsistencyCheck.RATE_TOTALS,
                    f"rate {total.rate.value} VAT {total.vat} != {expected_vat}",
                    {
                        "rate": total.rate.value,
                        "field": "vat",
                        "value": str(total.vat),
                        "expected": str(expected_vat),
                    },
                )
            )
    return problems


def _total_problems(invoice: Invoice, tolerance: Decimal) -> list[Problem]:
    net = sum((total.net for total in invoice.rate_totals), Decimal("0.00"))
    vat = sum((total.vat for total in invoice.rate_totals), Decimal("0.00"))
    comparisons = (
        ("total_net", invoice.total_net, net, "sum of rate nets"),
        ("total_vat", invoice.total_vat, vat, "sum of rate VATs"),
        ("total_gross", invoice.total_gross, invoice.total_net + invoice.total_vat, "net + VAT"),
    )
    return [
        Problem(
            ConsistencyCheck.TOTALS,
            f"{name} {value} != {label} {expected}",
            {"field": name, "value": str(value), "expected": str(expected)},
        )
        for name, value, expected, label in comparisons
        if abs(value - expected) > tolerance
    ]


def _date_and_identifier_problems(invoice: Invoice) -> list[Problem]:
    problems: list[Problem] = []
    payment = invoice.payment
    if payment.due_date < invoice.issue_date:
        problems.append(
            Problem(
                ConsistencyCheck.DUE_DATE,
                f"due date {payment.due_date} before issue date {invoice.issue_date}",
                {
                    "due_date": payment.due_date.isoformat(),
                    "issue_date": invoice.issue_date.isoformat(),
                },
            )
        )
    for code, party in (
        (ConsistencyCheck.SELLER_NIP, invoice.seller),
        (ConsistencyCheck.BUYER_NIP, invoice.buyer),
    ):
        if not is_valid_nip(party.nip):
            role = "seller" if code is ConsistencyCheck.SELLER_NIP else "buyer"
            problems.append(Problem(code, f"invalid {role} NIP {party.nip}", {"nip": party.nip}))

    account = payment.bank_account
    if payment.form is PaymentForm.TRANSFER and account is None:
        problems.append(Problem(ConsistencyCheck.BANK_ACCOUNT, "bank transfer without an account"))
    if account is not None and not is_valid_nrb(account):
        problems.append(
            Problem(
                ConsistencyCheck.BANK_ACCOUNT,
                "invalid bank account (NRB)",
                {"bank_account": account},
            )
        )

    if invoice.has_exempt_lines != (invoice.exemption_basis is not None):
        problems.append(
            Problem(
                ConsistencyCheck.EXEMPTION_BASIS,
                "exemption basis must be given exactly when a line is exempt (zw)",
                {"has_exempt_lines": str(invoice.has_exempt_lines).lower()},
            )
        )
    return problems
