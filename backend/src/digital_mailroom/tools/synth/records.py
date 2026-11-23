"""Ground-truth invoice records: the single source of truth every renderer consumes.

A record describes one cost invoice received by the organisation. The KSeF XML builder,
the PDF renderer and (through the PDF) the image degradation all render the same record,
and the manifest stores it as the expected extraction result, so every generated file has
a known correct answer.

Money is `Decimal` everywhere, never float. Amounts carry exactly 2 decimal places.
Arithmetic follows the FA(3) conventions (see FIELD_MAP section 10):

- line: `net_value = round_half_up(quantity * unit_net_price, 2)`
- per VAT rate: `net = sum of line net values`, `vat = round_half_up(net * rate, 2)`
  (VAT is computed on the per-rate sum, not per line)
- invoice: `total_net = sum of rate nets`, `total_vat = sum of rate VATs`,
  `total_gross = total_net + total_vat`

`InvoiceRecord` refuses records that break these rules, so a renderer is never fed an
inconsistent record. Stage 7 (deliberate defects) can switch off a single check by listing
its `ConsistencyCheck` value in `defects`; every other check still applies.
"""

import random
from collections.abc import Sequence
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Any, Final, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    model_validator,
)

from digital_mailroom.domain.organization import (
    ORGANIZATION_ADDRESS_LINE1,
    ORGANIZATION_ADDRESS_LINE2,
    ORGANIZATION_COUNTRY_CODE,
    ORGANIZATION_NAME,
    ORGANIZATION_NIP,
)
from digital_mailroom.domain.rules.bank_account import generate_nrb, is_valid_nrb
from digital_mailroom.domain.rules.nip import generate_nip, is_valid_nip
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

# Fixed inputs of the reproducible data set. Rules and evaluation use the same fixed
# reference date and never read the system clock.
DEFAULT_SEED: Final = 20261115
REFERENCE_DATE: Final = date(2026, 11, 15)

CURRENCY: Final = "PLN"
CENT: Final = Decimal("0.01")

# Bounds of the generated data (see generate_invoice_records).
ISSUE_WINDOW_DAYS: Final = 60
MAX_LINES: Final = 6


# ---------------------------------------------------------------------------- enums


class VatRate(StrEnum):
    """VAT rate codes, spelled exactly like FA(3) `FaWiersz/P_12` (`TStawkaPodatku`).

    Only the rates of plain domestic cost invoices are supported (MVP: 23, 8, 5, zw).
    The declaration order is the order of the FA(3) summary fields (P_13_1, P_13_2,
    P_13_3, P_13_7), which is also the order of `InvoiceRecord.rate_totals`.
    """

    RATE_23 = "23"
    RATE_8 = "8"
    RATE_5 = "5"
    EXEMPT = "zw"

    @property
    def percent(self) -> Decimal | None:
        """The rate as a percentage, or None for exempt sales (`zw`)."""
        return _RATE_PERCENT[self]

    @property
    def net_field(self) -> str:
        """FA(3) `Fa` element that holds the net sum of this rate."""
        return _RATE_FIELDS[self][0]

    @property
    def vat_field(self) -> str | None:
        """FA(3) `Fa` element that holds the VAT of this rate; None for `zw` (no VAT field)."""
        return _RATE_FIELDS[self][1]


_RATE_PERCENT: Final[dict[VatRate, Decimal | None]] = {
    VatRate.RATE_23: Decimal(23),
    VatRate.RATE_8: Decimal(8),
    VatRate.RATE_5: Decimal(5),
    VatRate.EXEMPT: None,
}

# FIELD_MAP section 5.2.
_RATE_FIELDS: Final[dict[VatRate, tuple[str, str | None]]] = {
    VatRate.RATE_23: ("P_13_1", "P_14_1"),
    VatRate.RATE_8: ("P_13_2", "P_14_2"),
    VatRate.RATE_5: ("P_13_3", "P_14_3"),
    VatRate.EXEMPT: ("P_13_7", None),
}


class PaymentForm(StrEnum):
    """FA(3) `Platnosc/FormaPlatnosci` codes (`TFormaPlatnosci`)."""

    CASH = "1"
    CARD = "2"
    VOUCHER = "3"
    CHEQUE = "4"
    CREDIT = "5"
    TRANSFER = "6"
    MOBILE = "7"


class ConsistencyCheck(StrEnum):
    """Checks `InvoiceRecord` runs on itself.

    Listing a value in `InvoiceRecord.defects` disables that one check, so stage 7 can
    build a record with exactly that deliberate flaw. Defects with other names (e.g. a
    duplicate number, a foreign buyer NIP) disable nothing.
    """

    LINE_POSITIONS = "line_positions"
    LINE_NET_VALUE = "line_net_value"
    RATE_TOTALS = "rate_totals"
    TOTALS = "totals"
    DUE_DATE = "due_date"
    SELLER_NIP = "seller_nip"
    BUYER_NIP = "buyer_nip"
    BANK_ACCOUNT = "bank_account"
    EXEMPTION_BASIS = "exemption_basis"


# ---------------------------------------------------------------- field types


def _reject_float(value: Any) -> Any:
    if isinstance(value, float):
        raise ValueError("use Decimal or str for amounts, not float")
    return value


def _max_places(places: int) -> Any:
    def check(value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("must be a finite number")
        exponent = value.as_tuple().exponent
        if isinstance(exponent, int) and exponent < -places:
            raise ValueError(f"at most {places} decimal places")
        return value

    return check


def _money(value: Decimal) -> Decimal:
    """Exactly 2 decimal places (FA(3) `TKwotowy`); the canonical form of every amount."""
    return value.quantize(CENT)


def _unit_price(value: Decimal) -> Decimal:
    """At least 2 decimal places: `150` -> `150.00`, `0.125` stays `0.125` (`TKwotowy2`)."""
    exponent = value.as_tuple().exponent
    return value.quantize(CENT) if isinstance(exponent, int) and exponent > -2 else value


def _quantity(value: Decimal) -> Decimal:
    """No trailing zeros: `3.00` -> `3`, `1.50` -> `1.5` (FA(3) `TIlosci`)."""
    if value == value.to_integral_value():
        return value.quantize(Decimal(1))
    return value.normalize()


def _positive(value: Decimal) -> Decimal:
    if value <= 0:
        raise ValueError("must be greater than zero")
    return value


def _collapse_whitespace(value: str) -> str:
    # FA(3) text fields are xsd:token: the XML and the PDF must show the same string.
    collapsed = " ".join(value.split())
    if not collapsed:
        raise ValueError("must not be blank")
    return collapsed


_DecimalIn = BeforeValidator(_reject_float)

Money = Annotated[Decimal, _DecimalIn, AfterValidator(_max_places(2)), AfterValidator(_money)]
UnitPrice = Annotated[
    Decimal,
    _DecimalIn,
    AfterValidator(_max_places(8)),
    AfterValidator(_positive),
    AfterValidator(_unit_price),
]
Quantity = Annotated[
    Decimal,
    _DecimalIn,
    AfterValidator(_max_places(6)),
    AfterValidator(_positive),
    AfterValidator(_quantity),
]
Text256 = Annotated[str, AfterValidator(_collapse_whitespace), Field(min_length=1, max_length=256)]
Text512 = Annotated[str, AfterValidator(_collapse_whitespace), Field(min_length=1, max_length=512)]
NipField = Annotated[str, Field(pattern=r"^[0-9]{10}$")]
NrbField = Annotated[str, Field(pattern=r"^[0-9]{26}$")]
CountryCode = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# ------------------------------------------------------------------------ models


class Party(_Frozen):
    """Seller or buyer. The address is two free-text lines, as in FA(3) `TAdres`:
    `address_line1` = street and number (AdresL1), `address_line2` = postal code and city
    (AdresL2). `nip` is 10 digits without separators; its checksum is checked by the record.
    """

    name: Text512
    nip: NipField
    address_line1: Text512
    address_line2: Text512
    country_code: CountryCode = "PL"


class InvoiceLine(_Frozen):
    """One invoice line (FA(3) `FaWiersz`): P_7 name, P_8A unit, P_8B quantity,
    P_9A unit net price, P_11 net value, P_12 VAT rate."""

    position: int = Field(ge=1)
    name: Text512
    unit: Text256
    quantity: Quantity
    unit_net_price: UnitPrice
    net_value: Money
    vat_rate: VatRate


class RateTotal(_Frozen):
    """Net sum and VAT of one rate (FA(3) `P_13_x` / `P_14_x`). `vat` is 0.00 for `zw`,
    which has no VAT field in FA(3)."""

    rate: VatRate
    net: Money
    vat: Money


class Payment(_Frozen):
    """FA(3) `Platnosc`: due date (`TerminPlatnosci/Termin`), payment form
    (`FormaPlatnosci`) and the seller's account (`RachunekBankowy/NrRB`, 26 digits)."""

    due_date: date
    form: PaymentForm
    bank_account: NrbField | None = None


class InvoiceRecord(_Frozen):
    """A complete, internally consistent cost invoice (plain domestic VAT invoice in PLN)."""

    number: Text256
    issue_date: date
    sale_date: date
    place_of_issue: Text256
    currency: Literal["PLN"] = CURRENCY
    seller: Party
    buyer: Party
    lines: tuple[InvoiceLine, ...] = Field(min_length=1)
    rate_totals: tuple[RateTotal, ...] = Field(min_length=1)
    total_net: Money
    total_vat: Money
    total_gross: Money
    payment: Payment
    # Legal basis of the exemption; required exactly when a line has the `zw` rate
    # (FA(3) Adnotacje/Zwolnienie/P_19A), e.g. "art. 43 ust. 1 pkt 37 ustawy o VAT".
    exemption_basis: Text256 | None = None
    # Deliberate defects (stage 7). Empty for the clean records of stage 1.
    defects: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        if len(set(self.defects)) != len(self.defects):
            raise ValueError("defects must not repeat")
        problems = [
            f"{check.value}: {message}"
            for check, message in _consistency_problems(self)
            if check.value not in self.defects
        ]
        if problems:
            raise ValueError("inconsistent invoice record: " + "; ".join(problems))
        return self

    @property
    def has_exempt_lines(self) -> bool:
        return any(line.vat_rate is VatRate.EXEMPT for line in self.lines)


# ------------------------------------------------------------------ arithmetic


def round_money(value: Decimal) -> Decimal:
    """Round half up to 0.01, the convention for every computed amount."""
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def line_net_value(quantity: Decimal, unit_net_price: Decimal) -> Decimal:
    return round_money(quantity * unit_net_price)


def vat_for(net: Decimal, rate: VatRate) -> Decimal:
    """VAT of a per-rate net sum; 0.00 for `zw`."""
    percent = rate.percent
    if percent is None:
        return round_money(Decimal(0))
    return round_money(net * percent / 100)


def compute_rate_totals(lines: Sequence[InvoiceLine]) -> tuple[RateTotal, ...]:
    """Per-rate totals in `VatRate` declaration order, only for the rates present."""
    totals: list[RateTotal] = []
    for rate in VatRate:
        nets = [line.net_value for line in lines if line.vat_rate is rate]
        if nets:
            net = sum(nets, Decimal("0.00"))
            totals.append(RateTotal(rate=rate, net=net, vat=vat_for(net, rate)))
    return tuple(totals)


def _consistency_problems(record: InvoiceRecord) -> list[tuple[ConsistencyCheck, str]]:
    problems: list[tuple[ConsistencyCheck, str]] = []

    positions = [line.position for line in record.lines]
    if positions != list(range(1, len(record.lines) + 1)):
        problems.append((ConsistencyCheck.LINE_POSITIONS, f"positions {positions}"))

    for line in record.lines:
        expected = line_net_value(line.quantity, line.unit_net_price)
        if line.net_value != expected:
            problems.append(
                (
                    ConsistencyCheck.LINE_NET_VALUE,
                    f"line {line.position} net {line.net_value} != {expected}",
                )
            )

    if record.rate_totals != compute_rate_totals(record.lines):
        problems.append((ConsistencyCheck.RATE_TOTALS, "rate totals do not match the lines"))

    net = sum((total.net for total in record.rate_totals), Decimal("0.00"))
    vat = sum((total.vat for total in record.rate_totals), Decimal("0.00"))
    if (record.total_net, record.total_vat, record.total_gross) != (net, vat, net + vat):
        problems.append(
            (
                ConsistencyCheck.TOTALS,
                f"totals {record.total_net}/{record.total_vat}/{record.total_gross} "
                f"!= {net}/{vat}/{net + vat}",
            )
        )

    if record.payment.due_date < record.issue_date:
        problems.append((ConsistencyCheck.DUE_DATE, "due date before issue date"))
    if not is_valid_nip(record.seller.nip):
        problems.append((ConsistencyCheck.SELLER_NIP, "invalid seller NIP"))
    if not is_valid_nip(record.buyer.nip):
        problems.append((ConsistencyCheck.BUYER_NIP, "invalid buyer NIP"))

    account = record.payment.bank_account
    if record.payment.form is PaymentForm.TRANSFER and account is None:
        problems.append((ConsistencyCheck.BANK_ACCOUNT, "bank transfer without an account"))
    if account is not None and not is_valid_nrb(account):
        problems.append((ConsistencyCheck.BANK_ACCOUNT, "invalid bank account (NRB)"))

    if record.has_exempt_lines != (record.exemption_basis is not None):
        problems.append(
            (
                ConsistencyCheck.EXEMPTION_BASIS,
                "exemption basis must be given exactly when a line is exempt (zw)",
            )
        )
    return problems


# -------------------------------------------------------------- record helpers


def organization_party() -> Party:
    """The organisation as the buyer of every generated cost invoice."""
    return Party(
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


def record_to_json(record: InvoiceRecord) -> dict[str, Any]:
    """JSON-safe dict: Decimals as strings (`"123.40"`), dates ISO, enums as their codes."""
    return record.model_dump(mode="json")


def record_from_json(data: dict[str, Any]) -> InvoiceRecord:
    return InvoiceRecord.model_validate(data)


# -------------------------------------------------------------------- generator

_LINE_COUNT_WEIGHTS: Final = (30, 25, 18, 12, 9, 6)  # 1..MAX_LINES lines
_DUE_DAYS: Final = (7, 7, 10, 14, 14, 14, 21, 30, 30)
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
    return style.format(
        seq=seq,
        mm=f"{issue_date.month:02d}",
        yyyy=f"{issue_date.year:04d}",
        yy=f"{issue_date.year % 100:02d}",
    )


def _quantity_for(rng: random.Random, item: Item) -> Decimal:
    if item.half_quantities:
        return Decimal(rng.randint(2 * item.quantity_min, 2 * item.quantity_max)) / 2
    return Decimal(rng.randint(item.quantity_min, item.quantity_max))


def _generate_one(
    fake: "Faker", seed: int, index: int, reference_date: date, buyer: Party
) -> InvoiceRecord:
    rng = _record_rng(seed, index)
    # Re-seeding the shared instance makes this record independent of the ones before it.
    fake.seed_instance(rng.getrandbits(64))

    kind = rng.choices(SELLER_KINDS, weights=[k.weight for k in SELLER_KINDS])[0]
    city = fake.city()
    seller_nip = generate_nip(rng)
    while seller_nip == buyer.nip:
        seller_nip = generate_nip(rng)
    seller = Party(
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
    lines: list[InvoiceLine] = []
    for position, item in enumerate(items, start=1):
        quantity = _quantity_for(rng, item)
        price = _pick_decimal(rng, item.price_min, item.price_max, item.price_step)
        lines.append(
            InvoiceLine(
                position=position,
                name=item.name,
                unit=item.unit,
                quantity=quantity,
                unit_net_price=price,
                net_value=line_net_value(quantity, price),
                vat_rate=VatRate(item.rate),
            )
        )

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
        payment=Payment(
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
    the due date 7-30 days after it; payment is always a bank transfer.
    """
    if count < 0:
        raise ValueError("count must not be negative")
    from faker import Faker  # synth group only, see the import block

    buyer = organization_party()
    fake = Faker("pl_PL")
    return [_generate_one(fake, seed, index, reference_date, buyer) for index in range(count)]
