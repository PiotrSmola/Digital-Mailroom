"""The invoice as data: what a VAT invoice says, whether or not it adds up.

`Invoice` is the shared target of every invoice source: the KSeF parser (stage 2), the
language-model extraction (stage 3) and the synthetic generator (whose `InvoiceRecord`
extends it). It checks types and formats only (dates, digit counts, decimal places,
enums) and never cross-field consistency, so it can hold exactly what a defective
document says: an official MF sample whose `P_15` is 1 grosz off, a scan with a wrong
VAT sum. The rules in `domain.rules.consistency` then report what does not add up.

It holds every legally valid plain domestic invoice: what FA(3) and art. 106e of the VAT
act allow to be absent is optional (`None`): the place of issue, the second address line,
a line's unit, quantity and unit price (utility bills print only net values), and the
payment details. `payment` itself is always present, with every detail optional, so the
JSON Schema needs no `anyOf` of an object and `null`, and every problem can point at a
stable path such as `payment.bank_account`. `InvoiceRecord` (the generator) makes all of
them required again.

Amounts are `Decimal` in Python (floats are refused) and strings in JSON and in the JSON
Schema, so a schema-constrained language model emits `"1234.50"`, never a binary float.
Canonical forms, so `str(value)` is already the FA(3) text: amounts with exactly 2 decimal
places (`"1950.00"`), unit prices with at least 2 and no other trailing zeros (`"12.50"`,
`"0.125"`), quantities without trailing zeros (`"650"`, `"2.5"`), text fields
whitespace-collapsed.

The JSON Schema and the model accept the same values (sign, zero, decimal places, at most
16 digits before the decimal point, non-blank text), but the model is deliberately more
lenient about how a value is written: the schema patterns give the one canonical spelling
that steers constrained decoding, while the model also accepts and normalises a JSON
integer (`2` -> `2.00`), an exponent (`1e2` -> `100.00`), a plus sign, leading and
trailing zeros (`1.500` -> `1.50`: trailing zeros are not decimal places) and
surrounding whitespace (`" 1.00"` -> `1.00`, `"  Jan   Kowalski "` -> `"Jan Kowalski"`),
so a model that ignores the schema still gives a usable invoice.
"""

import inspect
from collections.abc import Callable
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
# FA(3) amounts (`TKwotowy`, `TKwotowy2`, `TIlosci`) have at most 16 integer digits.
MAX_INTEGER_DIGITS: Final = 16
# Most lines one invoice may have: the limit of the accounting system the invoices are
# delivered to (docs/webhook.md, `invoice.lines`), so an invoice the mailroom holds can
# always be delivered. Checked by the model only: as `maxItems` in the JSON Schema it
# would expand into a thousand grammar rules in constrained decoding (see `llm.schema`).
MAX_LINES: Final = 1000


# ---------------------------------------------------------------------------- enums


class VatRate(StrEnum):
    """VAT rate as printed in the rate column: "23", "8" or "5" for 23 %, 8 % and 5 %;
    "0 KR" for the domestic 0 % rate (a document printing "0%" or "0 %");
    "zw" for an exempt sale ("zw", "zw.", "zwolnione")."""

    # The docstring is the JSON Schema description read by the language model. Codes
    # spelled exactly like FA(3) `FaWiersz/P_12` (`TStawkaPodatku`); only the rates of
    # plain domestic invoices. The declaration order is the order of the FA(3) summary
    # fields (P_13_1, P_13_2, P_13_3, P_13_6_1, P_13_7).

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
    """Payment form code: "1" gotówka (cash), "2" karta (card), "3" bon (voucher),
    "4" czek (cheque), "5" kredyt (credit), "6" przelew (bank transfer),
    "7" mobilna (mobile payment, e.g. BLIK)."""

    # The docstring is the JSON Schema description. FA(3) `Platnosc/FormaPlatnosci`
    # codes (`TFormaPlatnosci`).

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


type _Sign = Literal["any", "non_negative", "positive"]


def _decimal_check(places: int, sign: _Sign, canonical: Callable[[Decimal], Decimal]) -> Any:
    """Validator of a Decimal field: finite, at most `places` decimal places and
    `MAX_INTEGER_DIGITS` integer digits, the sign rule, then the canonical form.

    Any `decimal` error (e.g. `InvalidOperation` when quantizing a huge value) becomes a
    `ValueError`, so pydantic reports a `ValidationError` instead of crashing."""

    def check(value: Decimal) -> Decimal:
        try:
            if not value.is_finite():
                raise ValueError("must be a finite number")
            if value and value.adjusted() >= MAX_INTEGER_DIGITS:
                raise ValueError(f"at most {MAX_INTEGER_DIGITS} digits before the decimal point")
            if _decimal_places(value) > places:
                raise ValueError(f"at most {places} decimal places")
            if sign == "positive" and value <= 0:
                raise ValueError("must be greater than zero")
            if sign == "non_negative" and value < 0:
                raise ValueError("must not be negative")
            return canonical(value)
        except ArithmeticError as error:
            raise ValueError(f"not a usable number ({type(error).__name__})") from None

    return AfterValidator(check)


def _decimal_places(value: Decimal) -> int:
    """Significant decimal places: trailing zeros do not count (`1.500` has 1, `0.000` 0)."""
    _, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int) or exponent >= 0 or not any(digits):
        return 0
    places = -exponent
    for digit in reversed(digits):
        if digit or not places:
            break
        places -= 1
    return places


def _money(value: Decimal) -> Decimal:
    """Exactly 2 decimal places (FA(3) `TKwotowy`); the canonical form of every amount.
    A negative zero becomes `0.00`."""
    return abs(value.quantize(CENT)) if not value else value.quantize(CENT)


def _unit_price(value: Decimal) -> Decimal:
    """At least 2 decimal places: `150` -> `150.00`, `0.125` stays `0.125` (`TKwotowy2`);
    a negative zero becomes `0.00`."""
    if not value:
        return abs(value.quantize(CENT))
    places = _decimal_places(value)
    return value.quantize(CENT) if places <= 2 else value.quantize(Decimal(1).scaleb(-places))


def _quantity(value: Decimal) -> Decimal:
    """No trailing zeros: `3.00` -> `3`, `1.50` -> `1.5` (FA(3) `TIlosci`)."""
    if value == value.to_integral_value():
        return value.quantize(Decimal(1))
    return value.normalize()


def _decimal_string(pattern: str, description: str) -> WithJsonSchema:
    """JSON Schema of a Decimal field: a string with a pattern (never a JSON number)."""
    return WithJsonSchema({"type": "string", "pattern": pattern, "description": description})


_DecimalIn = BeforeValidator(_reject_float)

# The patterns follow the FA(3) types (TKwotowy, TKwotowy2, TIlosci): at most 16 integer
# digits, no sign where the model refuses negative values. A positive quantity has a
# non-zero digit; the alternatives spell that out without a lookahead, which some
# constrained-decoding engines do not support.
_INTEGER = r"(0|[1-9][0-9]{0,15})"
_POSITIVE_FRACTION = (
    r"0\.([1-9][0-9]{0,5}|0[1-9][0-9]{0,4}|00[1-9][0-9]{0,3}|000[1-9][0-9]{0,2}"
    r"|0000[1-9][0-9]?|00000[1-9])"
)
MONEY_PATTERN: Final = rf"^-?{_INTEGER}(\.[0-9]{{1,2}})?$"
UNIT_PRICE_PATTERN: Final = rf"^{_INTEGER}(\.[0-9]{{1,8}})?$"
QUANTITY_PATTERN: Final = rf"^([1-9][0-9]{{0,15}}(\.[0-9]{{1,6}})?|{_POSITIVE_FRACTION})$"

Money = Annotated[
    Decimal,
    _DecimalIn,
    _decimal_check(2, "any", _money),
    _decimal_string(MONEY_PATTERN, "Amount in PLN with a dot as decimal separator, e.g. 1234.50"),
]
UnitPrice = Annotated[
    Decimal,
    _DecimalIn,
    _decimal_check(8, "non_negative", _unit_price),
    _decimal_string(UNIT_PRICE_PATTERN, "Unit net price, e.g. 12.50; 0 for a free item"),
]
Quantity = Annotated[
    Decimal,
    _DecimalIn,
    _decimal_check(6, "positive", _quantity),
    _decimal_string(QUANTITY_PATTERN, "Quantity greater than zero, e.g. 2.5"),
]

# Non-blank text without surrounding whitespace (FA(3) text fields are `xsd:token`).
TEXT_PATTERN: Final = r"^\S(.*\S)?$"


def _collapse(max_length: int) -> AfterValidator:
    """Free text: whitespace collapsed (the XML and the PDF must show the same string),
    then 1..`max_length` characters."""

    def check(value: str) -> str:
        collapsed = " ".join(value.split())
        if not collapsed:
            raise ValueError("must not be blank")
        if len(collapsed) > max_length:
            raise ValueError(f"at most {max_length} characters")
        return collapsed

    return AfterValidator(check)


def _text_schema(max_length: int) -> WithJsonSchema:
    return WithJsonSchema(
        {"type": "string", "minLength": 1, "maxLength": max_length, "pattern": TEXT_PATTERN}
    )


Text256 = Annotated[str, _collapse(256), _text_schema(256)]
Text512 = Annotated[str, _collapse(512), _text_schema(512)]
IsoDate = Annotated[
    date,
    WithJsonSchema(
        {
            "type": "string",
            "format": "date",
            "pattern": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$",
        }
    ),
]
# `etd:TNrNIP` of FA(3): the format only; the checksum is a rule (`domain.rules.nip`).
NipField = Annotated[str, Field(pattern=r"^[1-9]((\d[1-9])|([1-9]\d))\d{7}$")]
NrbField = Annotated[str, Field(pattern=r"^[0-9]{26}$")]
CountryCode = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]
# An optional payment form is an inline enum next to `null`, not `anyOf` of a `$ref`.
OptionalPaymentForm = Annotated[
    PaymentForm | None,
    WithJsonSchema(
        {
            "anyOf": [
                {
                    "type": "string",
                    "enum": [form.value for form in PaymentForm],
                    "description": inspect.cleandoc(PaymentForm.__doc__ or ""),
                },
                {"type": "null"},
            ]
        }
    ),
]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# ------------------------------------------------------------------------ models


class Party(_Frozen):
    """Seller or buyer: name, NIP and the address in two free-text lines (FA(3) `TAdres`)."""

    name: Text512 = Field(description="Full name of the company or person, as printed")
    nip: NipField = Field(
        description="Polish tax id (NIP): exactly 10 digits, without dashes, spaces or PL"
    )
    address_line1: Text512 = Field(
        description="Street and number (FA(3) AdresL1), or the whole address if printed on one line"
    )
    address_line2: Text512 | None = Field(
        default=None,
        description="Postal code and city, e.g. 00-001 Warszawa (AdresL2); null when the "
        "whole address is in address_line1",
    )
    country_code: CountryCode = Field(
        default="PL", description="ISO 3166-1 alpha-2 country code, e.g. PL"
    )


class InvoiceLine(_Frozen):
    """One invoice line (FA(3) `FaWiersz`)."""

    position: int = Field(ge=1, description="Line number (Lp.), starting at 1")
    name: Text512 = Field(description="Name of the goods or service (P_7)")
    unit: Text256 | None = Field(
        default=None, description="Unit of measure as printed, e.g. szt., godz., kg (P_8A)"
    )
    quantity: Quantity | None = Field(default=None, description="Quantity (P_8B)")
    unit_net_price: UnitPrice | None = Field(
        default=None, description="Unit net price, cena jednostkowa netto (P_9A)"
    )
    net_value: Money = Field(description="Net value of the line, wartość netto (P_11)")
    vat_rate: VatRate


class RateTotal(_Frozen):
    """Net sum and VAT of one rate (FA(3) `P_13_x` / `P_14_x`)."""

    rate: VatRate
    net: Money = Field(description="Net sum of this rate")
    vat: Money = Field(description="VAT of this rate; 0.00 for 0 KR and zw")


class Payment(_Frozen):
    """FA(3) `Platnosc`: every detail is optional; an invoice may state none of them."""

    due_date: IsoDate | None = Field(
        default=None, description="Payment due date, termin płatności (TerminPlatnosci/Termin)"
    )
    form: OptionalPaymentForm = Field(default=None, description="Payment form (FormaPlatnosci)")
    bank_account: NrbField | None = Field(
        default=None,
        description="Seller's bank account (NRB, RachunekBankowy/NrRB): 26 digits, without "
        "spaces and without PL",
    )
    paid: bool = Field(
        default=False,
        description="True only when nothing is left to pay: the document states that the "
        "full amount was paid, e.g. Zapłacono with the full gross amount or Zapłacono w "
        "całości (Zaplacono). False for a partial payment, Zapłacono: 0,00 or Pozostało do "
        "zapłaty above 0,00",
    )
    payment_date: IsoDate | None = Field(
        default=None,
        description="Date of the full payment, data zapłaty (DataZaplaty); only when paid is "
        "true, otherwise null",
    )


def _at_most_lines(lines: tuple[InvoiceLine, ...]) -> tuple[InvoiceLine, ...]:
    if len(lines) > MAX_LINES:
        raise ValueError(f"at most {MAX_LINES} lines")
    return lines


class Invoice(_Frozen):
    """A plain domestic VAT invoice in PLN, as the document states it.

    Types and formats are checked; whether the amounts add up, the dates are in order and
    the identifiers pass their checksums is left to `domain.rules.consistency`.
    """

    number: Text256 = Field(description="Invoice number exactly as printed (P_2)")
    issue_date: IsoDate = Field(description="Issue date, data wystawienia (P_1)")
    sale_date: IsoDate = Field(
        description="Date of sale or delivery, data sprzedaży (P_6); the issue date when "
        "the document gives none"
    )
    place_of_issue: Text256 | None = Field(
        default=None, description="Place of issue, miejsce wystawienia (P_1M)"
    )
    currency: Literal["PLN"] = Field(default=CURRENCY, description="Currency code; only PLN")
    seller: Party
    buyer: Party
    lines: Annotated[tuple[InvoiceLine, ...], AfterValidator(_at_most_lines)] = Field(min_length=1)
    rate_totals: tuple[RateTotal, ...] = Field(
        min_length=1, description="Summary per VAT rate, one row per rate"
    )
    total_net: Money = Field(description="Total net amount, razem netto")
    total_vat: Money = Field(description="Total VAT amount, razem VAT")
    total_gross: Money = Field(description="Total gross amount, razem brutto (P_15)")
    payment: Payment
    exemption_basis: Text256 | None = Field(
        default=None,
        description="Legal basis of a VAT exemption (Zwolnienie/P_19A), e.g. art. 43 ust. 1 "
        "pkt 37 ustawy o VAT; null without exempt (zw) lines",
    )

    @property
    def has_exempt_lines(self) -> bool:
        return any(line.vat_rate is VatRate.EXEMPT for line in self.lines)
