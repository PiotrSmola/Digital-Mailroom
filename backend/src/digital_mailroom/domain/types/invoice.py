"""The invoice as data: what a VAT invoice says, whether or not it adds up.

`Invoice` is the shared target of every invoice source: the KSeF parser (stage 2), the
language-model extraction (stage 3) and the synthetic generator (whose `InvoiceRecord`
extends it). It checks types and formats only (dates, digit counts, decimal places,
enums) and never cross-field consistency, so it can hold exactly what a defective
document says: an official MF sample whose `P_15` is 1 grosz off, a scan with a wrong
VAT sum. The rules in `domain.rules.consistency` then report what does not add up.

Amounts are `Decimal` in Python (floats are refused) and strings in JSON and in the JSON
Schema, so a schema-constrained language model emits `"1234.50"`, never a binary float.
Canonical forms, so `str(value)` is already the FA(3) text: amounts with exactly 2 decimal
places (`"1950.00"`), unit prices with at least 2, quantities without trailing zeros
(`"650"`, `"2.5"`), text fields whitespace-collapsed.
"""

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, Final, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    WithJsonSchema,
)

CURRENCY: Final = "PLN"
CENT: Final = Decimal("0.01")


# ---------------------------------------------------------------------------- enums


class VatRate(StrEnum):
    """VAT rate codes, spelled exactly like FA(3) `FaWiersz/P_12` (`TStawkaPodatku`).

    Only the rates of plain domestic invoices are supported: 23, 8, 5, 0 (domestic,
    `0 KR`) and exempt (`zw`). The declaration order is the order of the FA(3) summary
    fields (P_13_1, P_13_2, P_13_3, P_13_6_1, P_13_7), which is also the order of
    `Invoice.rate_totals`.
    """

    RATE_23 = "23"
    RATE_8 = "8"
    RATE_5 = "5"
    RATE_0 = "0 KR"
    EXEMPT = "zw"

    @property
    def percent(self) -> Decimal | None:
        """The rate as a percentage (0 for `0 KR`), or None for exempt sales (`zw`)."""
        return _RATE_PERCENT[self]

    @property
    def net_field(self) -> str:
        """FA(3) `Fa` element that holds the net sum of this rate."""
        return _RATE_FIELDS[self][0]

    @property
    def vat_field(self) -> str | None:
        """FA(3) `Fa` element that holds the VAT of this rate; None for `0 KR` and `zw`
        (FA(3) has no VAT field for them)."""
        return _RATE_FIELDS[self][1]


_RATE_PERCENT: Final[dict[VatRate, Decimal | None]] = {
    VatRate.RATE_23: Decimal(23),
    VatRate.RATE_8: Decimal(8),
    VatRate.RATE_5: Decimal(5),
    VatRate.RATE_0: Decimal(0),
    VatRate.EXEMPT: None,
}

# FIELD_MAP section 5.2.
_RATE_FIELDS: Final[dict[VatRate, tuple[str, str | None]]] = {
    VatRate.RATE_23: ("P_13_1", "P_14_1"),
    VatRate.RATE_8: ("P_13_2", "P_14_2"),
    VatRate.RATE_5: ("P_13_3", "P_14_3"),
    VatRate.RATE_0: ("P_13_6_1", None),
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


def _decimal_string(pattern: str, description: str) -> WithJsonSchema:
    """JSON Schema of a Decimal field: a string with a pattern (never a JSON number)."""
    return WithJsonSchema({"type": "string", "pattern": pattern, "description": description})


_DecimalIn = BeforeValidator(_reject_float)

# The patterns follow the FA(3) types (TKwotowy, TKwotowy2, TIlosci) without the sign
# where the model refuses negative values.
Money = Annotated[
    Decimal,
    _DecimalIn,
    AfterValidator(_max_places(2)),
    AfterValidator(_money),
    _decimal_string(r"^-?(0|[1-9][0-9]{0,15})(\.[0-9]{1,2})?$", "Amount, e.g. 1234.50"),
]
UnitPrice = Annotated[
    Decimal,
    _DecimalIn,
    AfterValidator(_max_places(8)),
    AfterValidator(_positive),
    AfterValidator(_unit_price),
    _decimal_string(r"^(0|[1-9][0-9]{0,15})(\.[0-9]{1,8})?$", "Unit net price, e.g. 12.50"),
]
Quantity = Annotated[
    Decimal,
    _DecimalIn,
    AfterValidator(_max_places(6)),
    AfterValidator(_positive),
    AfterValidator(_quantity),
    _decimal_string(r"^(0|[1-9][0-9]{0,15})(\.[0-9]{1,6})?$", "Quantity, e.g. 2.5"),
]
Text256 = Annotated[str, AfterValidator(_collapse_whitespace), Field(min_length=1, max_length=256)]
Text512 = Annotated[str, AfterValidator(_collapse_whitespace), Field(min_length=1, max_length=512)]
# `etd:TNrNIP` of FA(3): the format only; the checksum is a rule (`domain.rules.nip`).
NipField = Annotated[str, Field(pattern=r"^[1-9]((\d[1-9])|([1-9]\d))\d{7}$")]
NrbField = Annotated[str, Field(pattern=r"^[0-9]{26}$")]
CountryCode = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# ------------------------------------------------------------------------ models


class Party(_Frozen):
    """Seller or buyer. The address is two free-text lines, as in FA(3) `TAdres`:
    `address_line1` = street and number (AdresL1), `address_line2` = postal code and city
    (AdresL2). `nip` is 10 digits without separators (format only, no checksum here).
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
    """Net sum and VAT of one rate (FA(3) `P_13_x` / `P_14_x`). `vat` is 0.00 for `0 KR`
    and `zw`, which have no VAT field in FA(3)."""

    rate: VatRate
    net: Money
    vat: Money


class Payment(_Frozen):
    """FA(3) `Platnosc`: due date (`TerminPlatnosci/Termin`), payment form
    (`FormaPlatnosci`) and the seller's account (`RachunekBankowy/NrRB`, 26 digits)."""

    due_date: date
    form: PaymentForm
    bank_account: NrbField | None = None


class Invoice(_Frozen):
    """A plain domestic VAT invoice in PLN, as the document states it.

    Types and formats are checked; whether the amounts add up, the dates are in order and
    the identifiers pass their checksums is left to `domain.rules.consistency`.
    """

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
    # Legal basis of the exemption (FA(3) Adnotacje/Zwolnienie/P_19A), e.g.
    # "art. 43 ust. 1 pkt 37 ustawy o VAT"; expected exactly when a line is `zw`.
    exemption_basis: Text256 | None = None

    @property
    def has_exempt_lines(self) -> bool:
        return any(line.vat_rate is VatRate.EXEMPT for line in self.lines)
