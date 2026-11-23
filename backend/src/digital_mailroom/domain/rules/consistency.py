"""Does an invoice add up? Cross-field checks on an `Invoice`, reported, never raised.

`consistency_problems` is shared by the synthetic generator (`InvoiceRecord` refuses any
problem it does not declare as a deliberate defect, with zero tolerance) and the invoice
rules of the pipeline (stage 2), which flag problems with the default 1-grosz tolerance:
real invoices, including an official MF sample, can be a grosz off.

Each problem carries a stable `code` (a `ConsistencyCheck` value, also used as the defect
name in the generator), a stable `kind` (`ProblemKind`: which of the code's cases it is),
a `field` pointer into the invoice (`payment.bank_account`, `lines[2].net_value`, with
0-based list indexes), an English message for logs and `params` (strings) for UI texts.
The panel picks its sentence by `(code, kind)` and marks `field` as `rule_failed`. The
table of codes, kinds, fields and params is in `tools/synth/README.md` ("Consistency
problems").
"""

import dataclasses
from collections.abc import Mapping
from decimal import Decimal
from enum import StrEnum
from typing import Final

from digital_mailroom.domain.rules.amounts import exact_context, line_net_value, vat_for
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
    PAYMENT = "payment"
    SELLER_NIP = "seller_nip"
    BUYER_NIP = "buyer_nip"
    BANK_ACCOUNT = "bank_account"
    EXEMPTION_BASIS = "exemption_basis"


class ProblemKind(StrEnum):
    """Which case of its check a problem is (stable, like the codes)."""

    NOT_SEQUENTIAL = "not_sequential"
    MISMATCH = "mismatch"
    MISSING_RATE = "missing_rate"
    UNEXPECTED_RATE = "unexpected_rate"
    DUPLICATE_RATE = "duplicate_rate"
    NET_MISMATCH = "net_mismatch"
    VAT_MISMATCH = "vat_mismatch"
    GROSS_MISMATCH = "gross_mismatch"
    BEFORE_ISSUE_DATE = "before_issue_date"
    CHECKSUM = "checksum"
    MISSING = "missing"
    UNEXPECTED = "unexpected"
    PAID_WITHOUT_DATE = "paid_without_date"
    DATE_WITHOUT_PAID = "date_without_paid"


@dataclasses.dataclass(frozen=True, slots=True)
class Problem:
    code: ConsistencyCheck
    kind: ProblemKind
    # Path of the offending value, e.g. `seller.nip`, `lines[0].net_value` (0-based).
    field: str
    message: str
    params: Mapping[str, str] = dataclasses.field(default_factory=dict)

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
    - `line_net_value`: net value = quantity x unit net price (rounded half up); lines
      without a quantity or a unit price (e.g. utility bills) are not checked;
    - `rate_totals`: one row per rate of the lines, in any order; a row of zeros for a
      rate without lines is ignored; a row's net is the sum of its lines' net values, its
      VAT = net x rate;
    - `totals`: total net and VAT are the sums of the rate totals, gross = net + VAT;
    - `due_date`: not before the issue date (not checked when paid or absent);
    - `payment`: `paid` and `payment_date` go together (a paid invoice states its payment
      date, an unpaid one has none);
    - `seller_nip`, `buyer_nip`: NIP checksums;
    - `bank_account`: an unpaid transfer names an account (not checked when the invoice is
      paid), and a given account passes mod 97 (always checked);
    - `exemption_basis`: given exactly when a line is exempt (`zw`).
    """
    if not tolerance.is_finite() or tolerance < 0:
        raise ValueError(f"tolerance must be a non-negative number, got {tolerance!r}")
    with exact_context():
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
                ProblemKind.NOT_SEQUENTIAL,
                "lines",
                f"positions {positions}",
                {"positions": ",".join(map(str, positions))},
            )
        )
    for index, line in enumerate(invoice.lines):
        if line.quantity is None or line.unit_net_price is None:
            continue
        expected = line_net_value(line.quantity, line.unit_net_price)
        if abs(line.net_value - expected) > tolerance:
            problems.append(
                Problem(
                    ConsistencyCheck.LINE_NET_VALUE,
                    ProblemKind.MISMATCH,
                    f"lines[{index}].net_value",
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
    check = ConsistencyCheck.RATE_TOTALS
    line_sums: dict[VatRate, Decimal] = {}
    line_counts: dict[VatRate, int] = {}
    for line in invoice.lines:
        line_sums[line.vat_rate] = line_sums.get(line.vat_rate, Decimal("0.00")) + line.net_value
        line_counts[line.vat_rate] = line_counts.get(line.vat_rate, 0) + 1

    problems: list[Problem] = []
    seen: set[VatRate] = set()
    for index, total in enumerate(invoice.rate_totals):
        rate = total.rate.value
        if total.net == 0 and total.vat == 0 and not line_sums.get(total.rate):
            continue  # a row of zeros adds nothing (some systems print every rate)
        path = f"rate_totals[{index}]"
        if total.rate in seen:
            problems.append(
                Problem(
                    check,
                    ProblemKind.DUPLICATE_RATE,
                    path,
                    f"rate {rate} listed more than once",
                    {"rate": rate},
                )
            )
            continue
        seen.add(total.rate)
        if total.rate not in line_sums:
            problems.append(
                Problem(
                    check,
                    ProblemKind.UNEXPECTED_RATE,
                    path,
                    f"rate {rate} has a total but no lines",
                    {"rate": rate, "net": str(total.net), "vat": str(total.vat)},
                )
            )
            continue
        line_sum = line_sums[total.rate]
        if abs(total.net - line_sum) > tolerance:
            problems.append(
                Problem(
                    check,
                    ProblemKind.NET_MISMATCH,
                    f"{path}.net",
                    f"rate {rate} net {total.net} != sum of lines {line_sum}",
                    {"rate": rate, "value": str(total.net), "expected": str(line_sum)},
                )
            )
        expected_vat = vat_for(total.net, total.rate)
        if abs(total.vat - expected_vat) > tolerance * line_counts[total.rate]:
            problems.append(
                Problem(
                    check,
                    ProblemKind.VAT_MISMATCH,
                    f"{path}.vat",
                    f"rate {rate} VAT {total.vat} != {expected_vat}",
                    {"rate": rate, "value": str(total.vat), "expected": str(expected_vat)},
                )
            )
    for rate_code in VatRate:
        line_sum = line_sums.get(rate_code, Decimal(0))
        if line_sum and rate_code not in seen:
            problems.append(
                Problem(
                    check,
                    ProblemKind.MISSING_RATE,
                    "rate_totals",
                    f"no total for rate {rate_code.value} (lines sum to {line_sum})",
                    {"rate": rate_code.value, "expected": str(line_sum)},
                )
            )
    return problems


def _total_problems(invoice: Invoice, tolerance: Decimal) -> list[Problem]:
    net = sum((total.net for total in invoice.rate_totals), Decimal("0.00"))
    vat = sum((total.vat for total in invoice.rate_totals), Decimal("0.00"))
    comparisons = (
        (ProblemKind.NET_MISMATCH, "total_net", invoice.total_net, net, "sum of rate nets"),
        (ProblemKind.VAT_MISMATCH, "total_vat", invoice.total_vat, vat, "sum of rate VATs"),
        (
            ProblemKind.GROSS_MISMATCH,
            "total_gross",
            invoice.total_gross,
            invoice.total_net + invoice.total_vat,
            "net + VAT",
        ),
    )
    return [
        Problem(
            ConsistencyCheck.TOTALS,
            kind,
            name,
            f"{name} {value} != {label} {expected}",
            {"value": str(value), "expected": str(expected)},
        )
        for kind, name, value, expected, label in comparisons
        if abs(value - expected) > tolerance
    ]


def _date_and_identifier_problems(invoice: Invoice) -> list[Problem]:
    problems: list[Problem] = []
    payment = invoice.payment
    due_date = payment.due_date
    if not payment.paid and due_date is not None and due_date < invoice.issue_date:
        problems.append(
            Problem(
                ConsistencyCheck.DUE_DATE,
                ProblemKind.BEFORE_ISSUE_DATE,
                "payment.due_date",
                f"due date {due_date} before issue date {invoice.issue_date}",
                {"due_date": due_date.isoformat(), "issue_date": invoice.issue_date.isoformat()},
            )
        )
    if payment.paid and payment.payment_date is None:
        problems.append(
            Problem(
                ConsistencyCheck.PAYMENT,
                ProblemKind.PAID_WITHOUT_DATE,
                "payment.payment_date",
                "paid, but no payment date",
            )
        )
    if not payment.paid and payment.payment_date is not None:
        problems.append(
            Problem(
                ConsistencyCheck.PAYMENT,
                ProblemKind.DATE_WITHOUT_PAID,
                "payment.paid",
                f"payment date {payment.payment_date} on an invoice that is not paid",
                {"payment_date": payment.payment_date.isoformat()},
            )
        )
    for code, role, party in (
        (ConsistencyCheck.SELLER_NIP, "seller", invoice.seller),
        (ConsistencyCheck.BUYER_NIP, "buyer", invoice.buyer),
    ):
        if not is_valid_nip(party.nip):
            problems.append(
                Problem(
                    code,
                    ProblemKind.CHECKSUM,
                    f"{role}.nip",
                    f"invalid {role} NIP {party.nip}",
                    {"nip": party.nip},
                )
            )

    account = payment.bank_account
    # Paid: no account is needed any more, but a printed one must still be a real one.
    if not payment.paid and account is None and payment.form is PaymentForm.TRANSFER:
        problems.append(
            Problem(
                ConsistencyCheck.BANK_ACCOUNT,
                ProblemKind.MISSING,
                "payment.bank_account",
                "bank transfer without an account",
            )
        )
    if account is not None and not is_valid_nrb(account):
        problems.append(
            Problem(
                ConsistencyCheck.BANK_ACCOUNT,
                ProblemKind.CHECKSUM,
                "payment.bank_account",
                "invalid bank account (NRB)",
                {"bank_account": account},
            )
        )

    basis = invoice.exemption_basis
    if invoice.has_exempt_lines and basis is None:
        problems.append(
            Problem(
                ConsistencyCheck.EXEMPTION_BASIS,
                ProblemKind.MISSING,
                "exemption_basis",
                "an exempt (zw) line needs the legal basis of the exemption",
            )
        )
    if not invoice.has_exempt_lines and basis is not None:
        problems.append(
            Problem(
                ConsistencyCheck.EXEMPTION_BASIS,
                ProblemKind.UNEXPECTED,
                "exemption_basis",
                "exemption basis given, but no line is exempt (zw)",
                {"exemption_basis": basis},
            )
        )
    return problems
