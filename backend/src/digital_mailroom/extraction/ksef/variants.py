"""FA(3) invoices the pipeline does not turn into an `Invoice` (FIELD_MAP section 11).

`Invoice` holds a plain domestic VAT invoice in PLN. Everything else (corrections,
advance and settlement invoices, foreign currency, the margin scheme, reverse charge,
...) goes to a person with the review reason `unsupported_variant` and one of the
`UnsupportedVariant` codes below. The checks run in a fixed order and the first hit
decides, so each document gets exactly one, stable reason.

Policy where FIELD_MAP section 11 lists a row but the invoice is still a plain one and
its amounts mean what `Invoice` says (tolerated, extracted): a JST or VAT-group buyer
(`Podmiot2/JST`, `GV` = 1) with its `Podmiot3`, other third parties, an attachment
(`Zalacznik`), and an extra settlement (`Fa/Rozliczenie`) that leaves the amount payable
at `P_15`. Also tolerated: an invoice for a receipt (`FP`), per-line sale dates (`P_6A`)
and an exemption (`zw`, with its basis).

Not tolerated: a `Rozliczenie` that changes the amount payable (`settlement_adjustment`:
`DoZaplaty` or `DoRozliczenia` differing from `P_15`, or charges and deductions that do
not cancel out), because `Invoice` has nowhere to keep it and the gross total would be
mistaken for what is due (official sample 26: a 5 PLN deposit, `DoZaplaty` 36.50 against
`P_15` 31.50); and a partly paid invoice (`partial_payment`, FIELD_MAP section 7).

lxml is untyped (`Any`); the element helpers stay in this module and `parser.py`.
"""

import dataclasses
from collections.abc import Callable
from decimal import Decimal
from enum import StrEnum
from typing import Any, Final

from digital_mailroom.extraction.ksef.schema import (
    FA3_FORM_CODE,
    FA3_FORM_VARIANT,
    FA3_NAMESPACE,
    FA3_SCHEMA_VERSION,
    FA3_SYSTEM_CODE,
)

# Root element of every KSeF e-invoice structure (FA(1), FA(2), FA(3)).
INVOICE_ROOT: Final = "Faktura"
# `Fa/RodzajFaktury`: the only kind the pipeline extracts.
PLAIN_INVOICE_KIND: Final = "VAT"
PLAIN_CURRENCY: Final = "PLN"
# `TWybor1` / `TWybor1_2`: "1" means yes.
YES: Final = "1"


class UnsupportedVariant(StrEnum):
    """Why an FA(3) document is not extracted (stable codes, `Finding.kind`)."""

    NOT_FA3 = "not_fa3"  # another structure or schema version
    CORRECTION = "correction"  # KOR, KOR_ZAL, KOR_ROZ
    ADVANCE = "advance"  # ZAL
    SETTLEMENT = "settlement"  # ROZ (after advances)
    SIMPLIFIED = "simplified"  # UPR
    FOREIGN_CURRENCY = "foreign_currency"
    MARGIN_SCHEME = "margin_scheme"
    REVERSE_CHARGE = "reverse_charge"
    SPLIT_PAYMENT = "split_payment"  # MPP
    CASH_ACCOUNTING = "cash_accounting"  # metoda kasowa
    SELF_BILLING = "self_billing"
    NEW_MEANS_OF_TRANSPORT = "new_means_of_transport"
    TRIANGULAR = "triangular"  # simplified triangular procedure
    CROSS_BORDER = "cross_border"  # 0 WDT, 0 EX, np I, np II
    SPECIAL_PROCEDURE = "special_procedure"  # OSS, Section XII chapter 6a
    TAXI_LUMP_SUM = "taxi_lump_sum"
    BUYER_WITHOUT_NIP = "buyer_without_nip"  # EU VAT number, other id or none
    # `Fa/Rozliczenie` changes the amount payable away from `P_15` (see the module doc).
    SETTLEMENT_ADJUSTMENT = "settlement_adjustment"
    GROSS_PRICING = "gross_pricing"  # P_9B / P_11A instead of P_9A / P_11
    DISCOUNT = "discount"  # P_10, a discount not included in the unit price
    HISTORICAL_VAT_RATE = "historical_vat_rate"  # 22 % or 7 %
    NO_LINES = "no_lines"
    INCOMPLETE_LINE = "incomplete_line"  # a line without name, net value or rate
    BUYER_INCOMPLETE = "buyer_incomplete"  # a buyer without name or address
    # `Platnosc/ZnacznikZaplatyCzesciowej` = 1: partly paid; `Invoice.payment` holds only
    # "paid" or "not paid", and either would misstate the amount still due.
    PARTIAL_PAYMENT = "partial_payment"


# `RodzajFaktury` values and what they mean (FIELD_MAP 5.4).
INVOICE_KIND_VARIANTS: Final = {
    "KOR": UnsupportedVariant.CORRECTION,
    "KOR_ZAL": UnsupportedVariant.CORRECTION,
    "KOR_ROZ": UnsupportedVariant.CORRECTION,
    "ZAL": UnsupportedVariant.ADVANCE,
    "ROZ": UnsupportedVariant.SETTLEMENT,
    "UPR": UnsupportedVariant.SIMPLIFIED,
}
# Elements that only a correction carries.
CORRECTION_ELEMENTS: Final = (
    "Fa/PrzyczynaKorekty",
    "Fa/TypKorekty",
    "Fa/DaneFaKorygowanej",
    "Fa/FaWiersz/StanPrzed",
)
ADVANCE_ELEMENTS: Final = ("Fa/ZaliczkaCzesciowa", "Fa/Zamowienie")
SETTLEMENT_ELEMENTS: Final = ("Fa/FakturaZaliczkowa",)
FOREIGN_CURRENCY_ELEMENTS: Final = (
    "Fa/P_14_1W",
    "Fa/P_14_2W",
    "Fa/P_14_3W",
    "Fa/P_14_4W",
    "Fa/KursWalutyZ",
    "Fa/FaWiersz/KursWaluty",
    "Fa/WarunkiTransakcji/KursUmowny",
    "Fa/WarunkiTransakcji/WalutaUmowna",
)
# `Adnotacje` markers (value 1 = applies), in FIELD_MAP order.
ANNOTATION_VARIANTS: Final = (
    ("Fa/Adnotacje/PMarzy/P_PMarzy", UnsupportedVariant.MARGIN_SCHEME),
    ("Fa/Adnotacje/P_18", UnsupportedVariant.REVERSE_CHARGE),
    ("Fa/Adnotacje/P_18A", UnsupportedVariant.SPLIT_PAYMENT),
    ("Fa/Adnotacje/P_16", UnsupportedVariant.CASH_ACCOUNTING),
    ("Fa/Adnotacje/P_17", UnsupportedVariant.SELF_BILLING),
    ("Fa/Adnotacje/NoweSrodkiTransportu/P_22", UnsupportedVariant.NEW_MEANS_OF_TRANSPORT),
    ("Fa/Adnotacje/P_23", UnsupportedVariant.TRIANGULAR),
)
# Each rate-based variant: the `FaWiersz/P_12` codes, then the `Fa` summary fields.
RATE_VARIANTS: Final = (
    (UnsupportedVariant.MARGIN_SCHEME, (), ("P_13_11",)),
    (UnsupportedVariant.REVERSE_CHARGE, ("oo",), ("P_13_10",)),
    (
        UnsupportedVariant.CROSS_BORDER,
        ("0 WDT", "0 EX", "np I", "np II"),
        ("P_13_6_2", "P_13_6_3", "P_13_8", "P_13_9"),
    ),
    (UnsupportedVariant.SPECIAL_PROCEDURE, (), ("P_13_5", "P_14_5")),
    (UnsupportedVariant.TAXI_LUMP_SUM, ("4", "3"), ("P_13_4", "P_14_4")),
)
# `FaWiersz` children that mark a variant whatever their value (except where noted).
LINE_MARKERS: Final = (
    ("P_12_Zal_15", UnsupportedVariant.SPLIT_PAYMENT),  # value 1
    ("P_12_XII", UnsupportedVariant.SPECIAL_PROCEDURE),
    ("P_9B", UnsupportedVariant.GROSS_PRICING),
    ("P_11A", UnsupportedVariant.GROSS_PRICING),
    ("P_10", UnsupportedVariant.DISCOUNT),
)
# A buyer identified otherwise than by a Polish NIP (`TPodmiot2` choice).
BUYER_OTHER_IDS: Final = ("KodUE", "NrVatUE", "NrID", "BrakID")
# Rates the schema still allows but `VatRate` does not hold (they ended in 2011).
HISTORICAL_RATES: Final = frozenset({"22", "7"})
# `Platnosc/ZnacznikZaplatyCzesciowej` (FIELD_MAP 7): 1 = partly paid (unsupported),
# 2 = paid in full in instalments (extracted as paid).
PARTIAL_PAYMENT_MARKER: Final = "Fa/Platnosc/ZnacznikZaplatyCzesciowej"
PARTLY_PAID: Final = "1"
# Required FA(3) elements the variant checks read; without them a document is only
# schema-invalid (see `unsupported_variant`).
REQUIRED_FOR_VARIANTS: Final = ("Fa", "Fa/RodzajFaktury", "Fa/KodWaluty")


@dataclasses.dataclass(frozen=True, slots=True)
class VariantHit:
    """The first reason a document is not extracted, with the element that showed it."""

    reason: UnsupportedVariant
    element: str  # path below the root, e.g. `Fa/RodzajFaktury`
    value: str | None = None

    def params(self) -> dict[str, str]:
        """JSON params for the review finding (strings, like the rule problems)."""
        result = {"reason": self.reason.value, "element": self.element}
        if self.value is not None:
            result["value"] = self.value
        return result


# --------------------------------------------------------------------- element helpers


def _path(path: str, namespace: str) -> str:
    return "/".join(f"{{{namespace}}}{step}" for step in path.split("/"))


def _texts(root: Any, path: str, namespace: str = FA3_NAMESPACE) -> list[str]:
    return [" ".join((node.text or "").split()) for node in root.iterfind(_path(path, namespace))]


def _first(root: Any, path: str, namespace: str = FA3_NAMESPACE) -> str | None:
    values = _texts(root, path, namespace)
    return values[0] if values else None


def _present(root: Any, path: str) -> bool:
    return root.find(_path(path, FA3_NAMESPACE)) is not None


def local_name(element: Any) -> str:
    tag = element.tag
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def namespace_of(element: Any) -> str:
    tag = element.tag
    return tag[1:].split("}", 1)[0] if isinstance(tag, str) and tag.startswith("{") else ""


# ----------------------------------------------------------------------------- checks


def _not_fa3(root: Any) -> VariantHit | None:
    namespace = namespace_of(root)
    if local_name(root) != INVOICE_ROOT or namespace != FA3_NAMESPACE:
        return VariantHit(UnsupportedVariant.NOT_FA3, "Faktura", namespace or None)
    code = root.find(_path("Naglowek/KodFormularza", FA3_NAMESPACE))
    expected = (
        ("Naglowek/KodFormularza", code.text if code is not None else None, FA3_FORM_CODE),
        (
            "Naglowek/KodFormularza/@kodSystemowy",
            code.get("kodSystemowy") if code is not None else None,
            FA3_SYSTEM_CODE,
        ),
        (
            "Naglowek/KodFormularza/@wersjaSchemy",
            code.get("wersjaSchemy") if code is not None else None,
            FA3_SCHEMA_VERSION,
        ),
        (
            "Naglowek/WariantFormularza",
            _first(root, "Naglowek/WariantFormularza"),
            FA3_FORM_VARIANT,
        ),
    )
    for element, value, wanted in expected:
        if (value or "").strip() != wanted:
            return VariantHit(UnsupportedVariant.NOT_FA3, element, value)
    return None


def _invoice_kind(root: Any) -> VariantHit | None:
    kind = _first(root, "Fa/RodzajFaktury")
    if kind in INVOICE_KIND_VARIANTS:
        return VariantHit(INVOICE_KIND_VARIANTS[kind], "Fa/RodzajFaktury", kind)
    if kind != PLAIN_INVOICE_KIND:  # a value a later schema might add
        return VariantHit(UnsupportedVariant.NOT_FA3, "Fa/RodzajFaktury", kind)
    for reason, elements in (
        (UnsupportedVariant.CORRECTION, CORRECTION_ELEMENTS),
        (UnsupportedVariant.ADVANCE, ADVANCE_ELEMENTS),
        (UnsupportedVariant.SETTLEMENT, SETTLEMENT_ELEMENTS),
    ):
        for element in elements:
            if _present(root, element):
                return VariantHit(reason, element)
    return None


def _currency(root: Any) -> VariantHit | None:
    currency = _first(root, "Fa/KodWaluty")
    if currency != PLAIN_CURRENCY:
        return VariantHit(UnsupportedVariant.FOREIGN_CURRENCY, "Fa/KodWaluty", currency)
    for element in FOREIGN_CURRENCY_ELEMENTS:
        if _present(root, element):
            return VariantHit(UnsupportedVariant.FOREIGN_CURRENCY, element)
    return None


def _annotations(root: Any) -> VariantHit | None:
    for element, reason in ANNOTATION_VARIANTS:
        if _first(root, element) == YES:
            return VariantHit(reason, element, YES)
    return None


def _rates(root: Any) -> VariantHit | None:
    line_rates = _texts(root, "Fa/FaWiersz/P_12")
    for reason, codes, summary_fields in RATE_VARIANTS:
        for rate in line_rates:
            if rate in codes:
                return VariantHit(reason, "Fa/FaWiersz/P_12", rate)
        for field in summary_fields:
            if _present(root, f"Fa/{field}"):
                return VariantHit(reason, f"Fa/{field}")
    return None


def _buyer(root: Any) -> VariantHit | None:
    for element in BUYER_OTHER_IDS:
        path = f"Podmiot2/DaneIdentyfikacyjne/{element}"
        if _present(root, path):
            return VariantHit(UnsupportedVariant.BUYER_WITHOUT_NIP, path)
    if not _present(root, "Podmiot2/DaneIdentyfikacyjne/NIP"):
        return VariantHit(UnsupportedVariant.BUYER_WITHOUT_NIP, "Podmiot2/DaneIdentyfikacyjne/NIP")
    return None


def _amount(value: str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(value)
    except ArithmeticError:
        return None


def _settlement_adjustment(root: Any) -> VariantHit | None:
    if not _present(root, "Fa/Rozliczenie"):
        return None
    gross = _amount(_first(root, "Fa/P_15"))
    for element in ("Fa/Rozliczenie/DoZaplaty", "Fa/Rozliczenie/DoRozliczenia"):
        value = _first(root, element)
        if value is not None and (gross is None or _amount(value) != gross):
            return VariantHit(UnsupportedVariant.SETTLEMENT_ADJUSTMENT, element, value)
    # Without a stated result: the charges and deductions themselves must cancel out.
    totals = []
    for kind in ("Obciazenia", "Odliczenia"):
        amounts = [_amount(value) for value in _texts(root, f"Fa/Rozliczenie/{kind}/Kwota")]
        if any(amount is None for amount in amounts):
            return VariantHit(UnsupportedVariant.SETTLEMENT_ADJUSTMENT, f"Fa/Rozliczenie/{kind}")
        totals.append(sum((amount for amount in amounts if amount is not None), Decimal(0)))
    if totals[0] != totals[1]:
        return VariantHit(UnsupportedVariant.SETTLEMENT_ADJUSTMENT, "Fa/Rozliczenie")
    return None


def _line_markers(root: Any) -> VariantHit | None:
    for child, reason in LINE_MARKERS:
        values = _texts(root, f"Fa/FaWiersz/{child}")
        if child == "P_12_Zal_15":
            values = [value for value in values if value == YES]
        elif child == "P_10":  # a zero discount changes nothing
            values = [value for value in values if not _is_zero(value)]
        if values:
            return VariantHit(reason, f"Fa/FaWiersz/{child}", values[0])
    return None


def _is_zero(value: str) -> bool:
    try:
        return Decimal(value) == 0
    except ArithmeticError:
        return False


def _historical_rates(root: Any) -> VariantHit | None:
    for rate in _texts(root, "Fa/FaWiersz/P_12"):
        if rate in HISTORICAL_RATES:
            return VariantHit(UnsupportedVariant.HISTORICAL_VAT_RATE, "Fa/FaWiersz/P_12", rate)
    return None


def _lines(root: Any) -> VariantHit | None:
    lines = root.findall(_path("Fa/FaWiersz", FA3_NAMESPACE))
    if not lines:
        return VariantHit(UnsupportedVariant.NO_LINES, "Fa/FaWiersz")
    for line in lines:
        for child in ("P_7", "P_11", "P_12"):
            if not _texts(line, child):
                return VariantHit(UnsupportedVariant.INCOMPLETE_LINE, f"Fa/FaWiersz/{child}")
    return None


def _buyer_details(root: Any) -> VariantHit | None:
    for element in ("Podmiot2/DaneIdentyfikacyjne/Nazwa", "Podmiot2/Adres"):
        if not _present(root, element):
            return VariantHit(UnsupportedVariant.BUYER_INCOMPLETE, element)
    return None


def _partial_payment(root: Any) -> VariantHit | None:
    value = _first(root, PARTIAL_PAYMENT_MARKER)
    if value == PARTLY_PAID:
        return VariantHit(UnsupportedVariant.PARTIAL_PAYMENT, PARTIAL_PAYMENT_MARKER, value)
    return None


# After `_not_fa3`: in FIELD_MAP section 11 order, then what `Invoice` itself cannot hold
# (lines, buyer, and last the payment state of section 7, the least structural one).
_CHECKS: Final[tuple[Callable[[Any], VariantHit | None], ...]] = (
    _invoice_kind,
    _currency,
    _annotations,
    _rates,
    _buyer,
    _settlement_adjustment,  # the "Extra settlement" row, before gross pricing
    _line_markers,
    _historical_rates,
    _lines,
    _buyer_details,
    _partial_payment,
)


def unsupported_variant(root: Any) -> VariantHit | None:
    """The first reason this KSeF document is not a plain domestic invoice, or None.

    `root` is the document element returned by `parse_fa3` (any `Faktura`, even one of
    another structure version, which gives `not_fa3`).

    An FA(3) document without the elements the variant is told by (`Fa`,
    `Fa/RodzajFaktury`, `Fa/KodWaluty`, all required) gives None: it is schema-invalid,
    and the schema messages say what is wrong better than a guessed variant would.
    """
    hit = _not_fa3(root)
    if hit is not None:
        return hit
    if any(not _present(root, element) for element in REQUIRED_FOR_VARIANTS):
        return None
    for check in _CHECKS:
        hit = check(root)
        if hit is not None:
            return hit
    return None
