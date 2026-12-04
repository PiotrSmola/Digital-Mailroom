"""Ground-truth invoice records: the single source of truth every renderer consumes.

A record describes one cost invoice received by the organisation. The KSeF XML builder,
the PDF renderer and (through the PDF) the image degradation all render the same record,
and the manifest stores it as the expected extraction result, so every generated file has
a known correct answer.

`InvoiceRecord` extends the lenient domain `Invoice` (`domain/types/invoice.py`) with
`defects`, makes the fields `Invoice` leaves optional required again (place of issue,
the second address line, a line's unit, quantity and unit price, the due date and the
payment form; never paid), so the renderers always get a complete invoice, and adds a
strict self-check: it refuses any problem reported by
`domain.rules.consistency.consistency_problems` (zero tolerance), so a renderer is never
fed an inconsistent record. Arithmetic: `domain/rules/amounts.py` (FA(3) conventions,
half-up rounding, VAT on the per-rate sum). Stage 7 (deliberate defects) allows a single
check to fail by listing its `ConsistencyCheck` code in `defects`; the record must then
really fail it, and every other check still applies.
"""

import itertools
import random
import re
import string
from collections.abc import Collection
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final, Literal, Self

from pydantic import ConfigDict, Field, model_validator

from digital_mailroom.domain.organization import (
    ORGANIZATION_ADDRESS_LINE1,
    ORGANIZATION_ADDRESS_LINE2,
    ORGANIZATION_COUNTRY_CODE,
    ORGANIZATION_NAME,
    ORGANIZATION_NIP,
)
from digital_mailroom.domain.rules.amounts import (
    compute_rate_totals,
    line_net_value,
    round_money,
    vat_for,
)
from digital_mailroom.domain.rules.bank_account import generate_nrb
from digital_mailroom.domain.rules.consistency import ConsistencyCheck, consistency_problems
from digital_mailroom.domain.rules.nip import generate_nip
from digital_mailroom.domain.types.invoice import (
    CENT,
    CURRENCY,
    Invoice,
    InvoiceLine,
    Party,
    Payment,
    PaymentForm,
    Quantity,
    RateTotal,
    Text256,
    Text512,
    UnitPrice,
    VatRate,
)
from digital_mailroom.tools.synth.catalogue import (
    LEGAL_FORMS,
    NUMBER_STYLES,
    SELLER_KINDS,
    Item,
    SellerKind,
)

if TYPE_CHECKING:
    # Faker is in the `synth` group only; importing it lazily keeps the record model and
    # the manifest usable from the runtime image (e.g. the pipeline reading a manifest).
    from faker import Faker

# The model and the arithmetic live in the domain layer; they are re-exported here so the
# renderers and tests keep one import location for everything about records.
__all__ = [
    "CENT",
    "CURRENCY",
    "DEFAULT_SEED",
    "DEFECT_RULES",
    "HISTORY_DEFECTS",
    "ISSUE_WINDOW_DAYS",
    "MAX_DUE_DAYS",
    "MPP_THRESHOLD",
    "REFERENCE_DATE",
    "ConsistencyCheck",
    "Defect",
    "Invoice",
    "InvoiceLine",
    "InvoiceRecord",
    "Party",
    "Payment",
    "PaymentForm",
    "RateTotal",
    "RecordLine",
    "RecordParty",
    "RecordPayment",
    "VatRate",
    "compute_rate_totals",
    "generate_invoice_records",
    "line_net_value",
    "organization_party",
    "record_from_json",
    "record_to_json",
    "round_money",
    "sibling_numbers",
    "vat_for",
    "with_defect",
    "with_number",
    "with_seller_of",
]

# Fixed inputs of the reproducible data set. Rules and evaluation use the same fixed
# reference date and never read the system clock.
DEFAULT_SEED: Final = 20261115
REFERENCE_DATE: Final = date(2026, 11, 15)

# Bounds of the generated data (see generate_invoice_records).
ISSUE_WINDOW_DAYS: Final = 60
MAX_LINES: Final = 6
# Split payment (MPP, FA(3) Adnotacje/P_18A) is mandatory above this gross amount when the
# invoice lists goods from annex 15 of the VAT act; generated invoices with such goods
# stay at or below it, so none of them legally requires MPP.
MPP_THRESHOLD: Final = Decimal("15000.00")


# ---------------------------------------------------------------------------- defects


class Defect(StrEnum):
    """Deliberate defects a record may declare (stage 7).

    The first group are the `ConsistencyCheck` codes: declaring one allows exactly that
    check to fail, and the record must really fail it. The rest are defects no
    self-check can see (they need the data set or the reference date); `foreign_buyer_nip`
    is verified against the organisation's NIP.
    """

    LINE_POSITIONS = "line_positions"
    LINE_NET_VALUE = "line_net_value"
    RATE_TOTALS = "rate_totals"
    TOTALS = "totals"
    DUE_DATE = "due_date"
    # Not declarable while a record is never paid and has no payment date (it cannot fail).
    PAYMENT = "payment"
    SELLER_NIP = "seller_nip"
    BUYER_NIP = "buyer_nip"
    BANK_ACCOUNT = "bank_account"
    EXEMPTION_BASIS = "exemption_basis"
    # Same seller NIP and number as another file of the data set.
    DUPLICATE_NUMBER = "duplicate_number"
    # A valid NIP, but not the organisation's: the invoice is addressed to someone else.
    FOREIGN_BUYER_NIP = "foreign_buyer_nip"
    # Issue date after the reference date.
    FUTURE_ISSUE_DATE = "future_issue_date"
    # The seller of an earlier invoice a person approved, with another bank account.
    BANK_ACCOUNT_CHANGED = "bank_account_changed"


_CHECK_CODES: Final = frozenset(check.value for check in ConsistencyCheck)
if _CHECK_CODES - {defect.value for defect in Defect}:
    raise RuntimeError("every ConsistencyCheck code must be a Defect")

# The validation rule (finding `code`) each defect breaks. A consistency defect breaks
# the check of the same name; the others break an invoice rule (`domain/rules/invoice.py`)
# or the account history check (`pipeline.contracts.BANK_ACCOUNT_CHANGED`).
DEFECT_RULES: Final[dict[Defect, str]] = {
    **{Defect(code): code for code in sorted(_CHECK_CODES)},
    Defect.DUPLICATE_NUMBER: "duplicate",
    Defect.FOREIGN_BUYER_NIP: "buyer_organization",
    Defect.FUTURE_ISSUE_DATE: "issue_date",
    Defect.BANK_ACCOUNT_CHANGED: "bank_account_changed",
}
if set(DEFECT_RULES) != set(Defect):
    raise RuntimeError("every Defect must name the rule it breaks")

# Defects that only show against an earlier invoice of the same seller (its anchor).
HISTORY_DEFECTS: Final = frozenset({Defect.DUPLICATE_NUMBER, Defect.BANK_ACCOUNT_CHANGED})


# ------------------------------------------------------------------------ the record


# The record parts make required what the lenient `Invoice` parts leave optional. They
# also accept an instance of the lenient part (`from_attributes`) and re-validate it, so
# `InvoiceRecord(lines=(InvoiceLine(...),))` keeps working.
_RECORD_PART: Final = ConfigDict(frozen=True, extra="forbid", from_attributes=True)


class RecordParty(Party):
    """A `Party` with both address lines."""

    model_config = _RECORD_PART

    address_line2: Text512


class RecordLine(InvoiceLine):
    """An `InvoiceLine` with unit, quantity and unit net price."""

    model_config = _RECORD_PART

    unit: Text256
    quantity: Quantity
    unit_net_price: UnitPrice


class RecordPayment(Payment):
    """An unpaid `Payment` with a due date and a form; the account stays optional (a
    record may declare the `bank_account` defect: a transfer without an account)."""

    model_config = _RECORD_PART

    due_date: date
    form: PaymentForm
    paid: Literal[False] = False
    payment_date: None = None


class InvoiceRecord(Invoice):
    """A generated invoice: the ground truth every renderer consumes.

    Every field a renderer prints is present (the `Record*` parts). On top of the
    `Invoice` format checks it runs `consistency_problems` with zero tolerance and refuses
    any problem that `defects` does not declare; every declared consistency defect must
    really fail, so `defects` always describes the record.
    """

    place_of_issue: Text256
    seller: RecordParty
    buyer: RecordParty
    lines: tuple[RecordLine, ...] = Field(min_length=1)
    payment: RecordPayment
    # Deliberate defects (stage 7). Empty for the clean records of stage 1.
    defects: tuple[Defect, ...] = ()

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        if len(set(self.defects)) != len(self.defects):
            raise ValueError("defects must not repeat")
        declared = {defect.value for defect in self.defects}
        problems = consistency_problems(self, tolerance=Decimal(0))
        undeclared = [str(problem) for problem in problems if problem.code.value not in declared]
        if undeclared:
            raise ValueError("inconsistent invoice record: " + "; ".join(undeclared))
        failing = {problem.code.value for problem in problems}
        passing = sorted((declared & _CHECK_CODES) - failing)
        if passing:
            raise ValueError("defects declare checks the record passes: " + ", ".join(passing))
        if Defect.FOREIGN_BUYER_NIP in self.defects and self.buyer.nip == ORGANIZATION_NIP:
            raise ValueError("defect foreign_buyer_nip declared, but the buyer is the organisation")
        return self


# -------------------------------------------------------------- record helpers


def organization_party() -> RecordParty:
    """The organisation as the buyer of every generated cost invoice."""
    return RecordParty(
        name=ORGANIZATION_NAME,
        nip=ORGANIZATION_NIP,
        address_line1=ORGANIZATION_ADDRESS_LINE1,
        address_line2=ORGANIZATION_ADDRESS_LINE2,
        country_code=ORGANIZATION_COUNTRY_CODE,
    )


def with_number(record: InvoiceRecord, number: str) -> InvoiceRecord:
    """The same invoice under another number (re-validated).

    The integration step gives every rendered file its own number, so the three forms
    of one record are not flagged as duplicates by the duplicate rule.
    """
    return InvoiceRecord.model_validate({**record.model_dump(), "number": number})


def with_seller_of(record: InvoiceRecord, anchor: InvoiceRecord) -> InvoiceRecord:
    """The record sent by the seller of `anchor`, paid to the same bank account: a
    returning supplier whose account a person already approved."""
    data = record.model_dump()
    data["seller"] = anchor.seller.model_dump()
    data["payment"]["bank_account"] = anchor.payment.bank_account
    return InvoiceRecord.model_validate(data)


def with_defect(
    record: InvoiceRecord,
    defect: Defect,
    *,
    seed: int,
    index: int,
    reference_date: date,
    anchor: InvoiceRecord | None = None,
) -> InvoiceRecord:
    """The record with one schema-valid defect that breaks exactly `DEFECT_RULES[defect]`.

    `anchor` is an earlier, clean invoice (one a person approved) and is required by the
    `HISTORY_DEFECTS`: `duplicate_number` re-sends the anchor's number, dates and payment
    terms from the anchor's seller with other lines; `bank_account_changed` comes from the
    anchor's seller with another valid account. Randomness comes from `(seed, index)`.
    """
    if (anchor is None) == (defect in HISTORY_DEFECTS):
        raise ValueError(
            f"defect {defect.value} {'needs' if anchor is None else 'takes no'} anchor"
        )
    rng = random.Random(f"invoice-defect:{defect.value}:{seed}:{index}")
    data = record.model_dump()
    if defect is Defect.TOTALS:
        data["total_gross"] = record.total_gross + Decimal("1.00")
    elif defect is Defect.SELLER_NIP:
        nip = record.seller.nip
        data["seller"]["nip"] = nip[:-1] + str((int(nip[-1]) + 1) % 10)
    elif defect is Defect.FOREIGN_BUYER_NIP:
        nip = generate_nip(rng)
        while nip in (record.seller.nip, ORGANIZATION_NIP):
            nip = generate_nip(rng)
        data["buyer"]["nip"] = nip
    elif defect is Defect.FUTURE_ISSUE_DATE:
        shift = reference_date + timedelta(days=rng.randint(1, 14)) - record.issue_date
        issue_date = record.issue_date + shift
        data["number"] = _renumbered(record.number, record.issue_date, issue_date)
        data["issue_date"] = issue_date
        data["sale_date"] = record.sale_date + shift
        data["payment"]["due_date"] = record.payment.due_date + shift
    elif defect is Defect.DUE_DATE:
        data["payment"]["due_date"] = record.issue_date - timedelta(days=rng.randint(1, 10))
    elif defect is Defect.DUPLICATE_NUMBER and anchor is not None:
        data["seller"] = anchor.seller.model_dump()
        data["number"] = anchor.number
        data["issue_date"] = anchor.issue_date
        data["sale_date"] = anchor.sale_date
        data["place_of_issue"] = anchor.place_of_issue
        data["payment"] = anchor.payment.model_dump()
    elif defect is Defect.BANK_ACCOUNT_CHANGED and anchor is not None:
        data["seller"] = anchor.seller.model_dump()
        account = record.payment.bank_account
        while account is None or account == anchor.payment.bank_account:
            account = generate_nrb(rng)
        data["payment"]["bank_account"] = account
    else:
        raise ValueError(f"defect {defect.value} is not generated for evaluation")
    data["defects"] = (defect,)
    return InvoiceRecord.model_validate(data)


def _renumbered(number: str, old: date, new: date) -> str:
    """`number` in its catalogue style for another issue date (the running number kept);
    a number in no style is kept as it is."""
    for style in NUMBER_STYLES:
        match = _style_pattern(style, old).fullmatch(number)
        if match is not None:
            return _format_number(style, int(match.group("seq")), new)
    return number


def sibling_numbers(record: Invoice, count: int, *, used: Collection[str] = ()) -> tuple[str, ...]:
    """`count` distinct invoice numbers of the record's seller, the record's own first.

    The others continue the seller's running number in the same style (`FV/12/11/2026`,
    `FV/13/11/2026`, ...), so each form of one record can carry its own, plausible number.
    A number in none of the catalogue styles gets a suffix (`X/1-2`, `X/1-3`). Skip
    numbers already reserved in the dataset.
    """
    if count < 1:
        raise ValueError("count must be at least 1")
    for style in NUMBER_STYLES:
        match = _style_pattern(style, record.issue_date).fullmatch(record.number)
        if match is not None:
            seq = int(match.group("seq"))
            following = (
                _format_number(style, candidate, record.issue_date)
                for candidate in itertools.count(seq + 1)
            )
            break
    else:
        following = (f"{record.number}-{suffix}" for suffix in itertools.count(2))
    candidates = itertools.chain((record.number,), following)
    return tuple(itertools.islice((number for number in candidates if number not in used), count))


def _date_fields(issue_date: date) -> dict[str, str]:
    return {
        "mm": f"{issue_date.month:02d}",
        "yyyy": f"{issue_date.year:04d}",
        "yy": f"{issue_date.year % 100:02d}",
    }


def _format_number(style: str, seq: int, issue_date: date) -> str:
    return style.format(seq=seq, **_date_fields(issue_date))


def _style_pattern(style: str, issue_date: date) -> re.Pattern[str]:
    """Regex matching the numbers `style` gives for `issue_date`; the group `seq` holds the
    running number."""
    values = _date_fields(issue_date)
    parts: list[str] = []
    for literal, name, spec, _ in string.Formatter().parse(style):
        parts.append(re.escape(literal))
        if name is None:
            continue
        if name == "seq":
            width = int((spec or "").removesuffix("d") or "1")
            parts.append(rf"(?P<seq>[0-9]{{{width},}})")
        else:
            parts.append(re.escape(format(values[name], spec or "")))
    return re.compile("".join(parts))


def record_to_json(record: InvoiceRecord) -> dict[str, Any]:
    """JSON-safe dict: Decimals as strings (`"123.40"`), dates ISO, enums as their codes."""
    return record.model_dump(mode="json")


def record_from_json(data: dict[str, Any]) -> InvoiceRecord:
    return InvoiceRecord.model_validate(data)


# -------------------------------------------------------------------- generator

_LINE_COUNT_WEIGHTS: Final = (30, 25, 18, 12, 9, 6)  # 1..MAX_LINES lines
_DUE_DAYS: Final = (7, 7, 10, 14, 14, 14, 21, 30, 30)
MAX_DUE_DAYS: Final = max(_DUE_DAYS)
_SALE_OFFSET_WEIGHTS: Final = (60, 12, 10, 8, 6, 4)  # sale date 0..5 days before issue


def _record_rng(seed: int, index: int) -> random.Random:
    # String seeds are hashed with SHA-512, independent of PYTHONHASHSEED, so record
    # `index` is the same whatever `count` is.
    return random.Random(f"digital-mailroom:invoice:{seed}:{index}")


def _pick_decimal(rng: random.Random, low: str, high: str, step: str) -> Decimal:
    lo, hi, st = Decimal(low), Decimal(high), Decimal(step)
    steps = int((hi - lo) / st)
    return lo + st * rng.randint(0, steps)


def _seller_name(rng: random.Random, fake: "Faker", kind: SellerKind) -> str:
    prefix = rng.choice(kind.name_prefixes)
    allowed = [
        (form, weight)
        for form, weight in LEGAL_FORMS
        if kind.legal_forms is None or form in kind.legal_forms
    ]
    forms = [form for form, _ in allowed]
    legal_form = rng.choices(forms, weights=[weight for _, weight in allowed])[0]
    if legal_form is None:
        return f"{prefix} {fake.first_name()} {fake.last_name()}"
    if rng.random() < 0.3:
        return f"{prefix} {fake.last_name()} i {fake.last_name()} {legal_form}"
    return f"{prefix} {fake.last_name()} {legal_form}"


def _invoice_number(rng: random.Random, issue_date: date) -> str:
    style = rng.choice(NUMBER_STYLES)
    monthly = "{mm}" in style
    seq = rng.randint(1, 180) if monthly else rng.randint(1, 140 * issue_date.month)
    return _format_number(style, seq, issue_date)


def _quantity_for(rng: random.Random, item: Item) -> Decimal:
    if item.half_quantities:
        return Decimal(rng.randint(2 * item.quantity_min, 2 * item.quantity_max)) / 2
    return Decimal(rng.randint(item.quantity_min, item.quantity_max))


def _make_lines(specs: list[tuple[Item, Decimal, Decimal]]) -> list[RecordLine]:
    return [
        RecordLine(
            position=position,
            name=item.name,
            unit=item.unit,
            quantity=quantity,
            unit_net_price=price,
            net_value=line_net_value(quantity, price),
            vat_rate=VatRate(item.rate),
        )
        for position, (item, quantity, price) in enumerate(specs, start=1)
    ]


def _gross(lines: list[RecordLine]) -> Decimal:
    return sum((total.net + total.vat for total in compute_rate_totals(lines)), Decimal("0.00"))


def _cap_annex_15(specs: list[tuple[Item, Decimal, Decimal]]) -> None:
    """Lower quantities until an invoice with annex-15 goods is at most `MPP_THRESHOLD`
    gross: always the largest line that can still go down, one step at a time. Uses no
    randomness, so the rest of the record is unchanged."""
    if not any(item.annex_15 for item, _, _ in specs):
        return
    while _gross(_make_lines(specs)) > MPP_THRESHOLD:
        reducible = [
            index
            for index, (item, quantity, _) in enumerate(specs)
            if quantity - _quantity_step(item) >= item.quantity_min
        ]
        if not reducible:
            raise RuntimeError("cannot bring an invoice with annex-15 goods under the threshold")
        index = max(reducible, key=lambda i: (specs[i][1] * specs[i][2], -i))
        item, quantity, price = specs[index]
        specs[index] = (item, quantity - _quantity_step(item), price)


def _quantity_step(item: Item) -> Decimal:
    return Decimal("0.5") if item.half_quantities else Decimal(1)


def _generate_one(
    fake: "Faker", seed: int, index: int, reference_date: date, buyer: RecordParty
) -> InvoiceRecord:
    rng = _record_rng(seed, index)
    # Re-seeding the shared instance makes this record independent of the ones before it.
    fake.seed_instance(rng.getrandbits(64))

    kind = rng.choices(SELLER_KINDS, weights=[k.weight for k in SELLER_KINDS])[0]
    city = fake.city()
    seller_nip = generate_nip(rng)
    while seller_nip == buyer.nip:
        seller_nip = generate_nip(rng)
    seller = RecordParty(
        name=_seller_name(rng, fake, kind),
        nip=seller_nip,
        address_line1=fake.street_address(),
        address_line2=f"{fake.postcode()} {city}",
        country_code="PL",
    )

    issue_date = reference_date - timedelta(days=rng.randint(0, ISSUE_WINDOW_DAYS))
    sale_offset = rng.choices(range(len(_SALE_OFFSET_WEIGHTS)), weights=_SALE_OFFSET_WEIGHTS)[0]
    sale_date = issue_date - timedelta(days=sale_offset)
    due_date = issue_date + timedelta(days=rng.choice(_DUE_DAYS))

    count = rng.choices(range(1, MAX_LINES + 1), weights=_LINE_COUNT_WEIGHTS)[0]
    items = rng.sample(kind.items, k=min(count, len(kind.items)))
    specs: list[tuple[Item, Decimal, Decimal]] = []
    for item in items:
        quantity = _quantity_for(rng, item)
        price = _pick_decimal(rng, item.price_min, item.price_max, item.price_step)
        specs.append((item, quantity, price))
    _cap_annex_15(specs)
    lines = _make_lines(specs)

    rate_totals = compute_rate_totals(lines)
    total_net = sum((total.net for total in rate_totals), Decimal("0.00"))
    total_vat = sum((total.vat for total in rate_totals), Decimal("0.00"))
    has_exempt = any(line.vat_rate is VatRate.EXEMPT for line in lines)

    return InvoiceRecord(
        number=_invoice_number(rng, issue_date),
        issue_date=issue_date,
        sale_date=sale_date,
        place_of_issue=city,
        seller=seller,
        buyer=buyer,
        lines=tuple(lines),
        rate_totals=rate_totals,
        total_net=total_net,
        total_vat=total_vat,
        total_gross=total_net + total_vat,
        payment=RecordPayment(
            due_date=due_date,
            form=PaymentForm.TRANSFER,
            bank_account=generate_nrb(rng),
        ),
        exemption_basis=kind.exemption_basis if has_exempt else None,
    )


def generate_invoice_records(
    seed: int = DEFAULT_SEED, count: int = 20, reference_date: date = REFERENCE_DATE
) -> list[InvoiceRecord]:
    """`count` clean, consistent cost invoices addressed to the organisation.

    Deterministic: the same `(seed, reference_date)` gives identical records, and record
    `i` does not depend on `count`. Issue dates fall within 60 days before
    `reference_date` (never after it), the sale date is 0-5 days before the issue date,
    the due date 7-30 days after it; payment is always a bank transfer. Invoices with
    annex-15 goods (laptops) stay at or below `MPP_THRESHOLD` gross, so none requires
    split payment. Rates 23, 8, 5 and `zw` occur; `0 KR` is supported by the model and the
    renderers but not generated (a training company's suppliers do not use it).
    """
    if count < 0:
        raise ValueError("count must not be negative")
    from faker import Faker  # synth group only, see the import block

    buyer = organization_party()
    fake = Faker("pl_PL")
    return [_generate_one(fake, seed, index, reference_date, buyer) for index in range(count)]
