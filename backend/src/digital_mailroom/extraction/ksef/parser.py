"""KSeF FA(3) XML -> `Invoice`: the deterministic extractor of the pipeline.

The document is read with `parse_fa3` (safe, offline, schema-checked), then:

1. not a `Faktura` at all -> `NotKsef` (the text stage never sends such a file here);
2. a `Faktura` of another structure, or an FA(3) variant `Invoice` cannot hold
   (`variants.unsupported_variant`, e.g. a correction or a partly paid invoice) ->
   `Unsupported` with the reason;
3. schema-invalid -> `SchemaInvalid` with the validator's messages (also an FA(3)
   document missing `Fa` or `Fa/RodzajFaktury`, whose variant cannot be told);
4. otherwise the elements are mapped to a lenient `Invoice` -> `Extracted`.

The mapping takes element texts as they are and does no arithmetic, except the overall net
and VAT, which FA(3) does not carry (the sums of the `P_13_x` and `P_14_x` present), so the
rules can report a document exactly as it is (sample 1's `P_15` is 1 grosz off). Absent
optional parts stay absent: no unit, quantity or price on a utility bill, no `Platnosc`.

- sale date: `P_6`, else the end of `OkresFa`, else the latest per-line `P_6A`, else `P_1`;
- payment: the first `TerminPlatnosci/Termin`, `FormaPlatnosci`, the first
  `RachunekBankowy/NrRB` (spaces and a `PL` prefix removed); paid when `Zaplacono` = 1 or
  the instalments add up to the whole (`ZnacznikZaplatyCzesciowej` = 2), with the payment
  date (`DataZaplaty`, or the last instalment's date). Partly paid
  (`ZnacznikZaplatyCzesciowej` = 1) never gets here: it is the `partial_payment` variant;
- exemption basis: `P_19A`, else `P_19B`, else `P_19C`.
"""

import dataclasses
from collections.abc import Mapping
from decimal import Decimal
from typing import Any, Final

import pydantic

from digital_mailroom.domain.rules.bank_account import normalize_nrb
from digital_mailroom.domain.types.invoice import Invoice, VatRate
from digital_mailroom.extraction.ksef.schema import FA3_NAMESPACE, parse_fa3
from digital_mailroom.extraction.ksef.variants import (
    INVOICE_ROOT,
    VariantHit,
    local_name,
    unsupported_variant,
)

# At most this many schema messages travel into a finding (the first ones say enough).
MAX_REPORTED_PROBLEMS: Final = 5


@dataclasses.dataclass(frozen=True, slots=True)
class Extracted:
    invoice: Invoice


@dataclasses.dataclass(frozen=True, slots=True)
class Unsupported:
    variant: VariantHit


@dataclasses.dataclass(frozen=True, slots=True)
class SchemaInvalid:
    problems: tuple[str, ...]


@dataclasses.dataclass(frozen=True, slots=True)
class NotKsef:
    """Not well-formed, a DOCTYPE, or a root other than `Faktura`."""

    problems: tuple[str, ...]


@dataclasses.dataclass(frozen=True, slots=True)
class Unmappable:
    """Schema-valid plain FA(3) that `Invoice` still refuses (pydantic's messages)."""

    problems: tuple[str, ...]


KsefExtraction = Extracted | Unsupported | SchemaInvalid | NotKsef | Unmappable


class KsefXmlExtractor:
    """Reads an FA(3) invoice deterministically: no model, every field from the XML."""

    def extract(self, xml: bytes) -> KsefExtraction:
        root, problems = parse_fa3(xml)
        if root is None or local_name(root) != INVOICE_ROOT:
            return NotKsef(tuple(problems[:MAX_REPORTED_PROBLEMS]))
        # The variant first: an FA(2) invoice is also schema-invalid, but "not FA(3)"
        # tells a person more than a list of schema messages.
        variant = unsupported_variant(root)
        if variant is not None:
            return Unsupported(variant)
        if problems:
            return SchemaInvalid(tuple(problems[:MAX_REPORTED_PROBLEMS]))
        try:
            return Extracted(Invoice.model_validate(invoice_data(root)))
        except pydantic.ValidationError as error:
            messages = [
                f"{'.'.join(map(str, item['loc']))}: {item['msg']}" for item in error.errors()
            ]
            return Unmappable(tuple(messages[:MAX_REPORTED_PROBLEMS]))


# --------------------------------------------------------------------------- mapping


def _text(node: Any, path: str) -> str | None:
    """Whitespace-collapsed text of the first match (`xsd:token`), None when absent."""
    if node is None:
        return None
    found = node.find(_qualified(path))
    if found is None:
        return None
    text = " ".join((found.text or "").split())
    return text or None


def _qualified(path: str) -> str:
    return "/".join(f"{{{FA3_NAMESPACE}}}{step}" for step in path.split("/"))


def _all_texts(node: Any, path: str) -> list[str]:
    values = (" ".join((found.text or "").split()) for found in node.iterfind(_qualified(path)))
    return [value for value in values if value]


def _party(node: Any) -> dict[str, Any]:
    party = {
        "name": _text(node, "DaneIdentyfikacyjne/Nazwa"),
        "nip": _text(node, "DaneIdentyfikacyjne/NIP"),
        "address_line1": _text(node, "Adres/AdresL1"),
        "address_line2": _text(node, "Adres/AdresL2"),
    }
    country_code = _text(node, "Adres/KodKraju")  # required by TAdres; PL if ever absent
    return party if country_code is None else {**party, "country_code": country_code}


def _sale_date(fa: Any, issue_date: str | None) -> str | None:
    line_dates = _all_texts(fa, "FaWiersz/P_6A")
    return (
        _text(fa, "P_6")
        or _text(fa, "OkresFa/P_6_Do")
        or (max(line_dates) if line_dates else None)  # ISO dates sort as text
        or issue_date
    )


def _payment(fa: Any) -> dict[str, Any]:
    block = fa.find(_qualified("Platnosc"))
    if block is None:
        return {}
    due_dates = _all_texts(block, "TerminPlatnosci/Termin")
    accounts = _all_texts(block, "RachunekBankowy/NrRB")
    paid = _text(block, "Zaplacono") == "1"
    payment_date = _text(block, "DataZaplaty")
    if _text(block, "ZnacznikZaplatyCzesciowej") == "2":  # paid in full, in instalments
        instalment_dates = _all_texts(block, "ZaplataCzesciowa/DataZaplatyCzesciowej")
        paid = True
        payment_date = max(instalment_dates) if instalment_dates else None
    return {
        "due_date": due_dates[0] if due_dates else None,
        "form": _text(block, "FormaPlatnosci"),
        "bank_account": normalize_nrb(accounts[0]) if accounts else None,
        "paid": paid,
        "payment_date": payment_date if paid else None,
    }


def _rate_totals(fa: Any) -> list[dict[str, str]]:
    totals = []
    for rate in VatRate:
        net = _text(fa, rate.net_field)
        if net is not None:
            vat = _text(fa, rate.vat_field) if rate.vat_field else None
            totals.append({"rate": rate.value, "net": net, "vat": vat or "0"})
    return totals


def _lines(fa: Any) -> list[dict[str, Any]]:
    return [
        {
            "position": _text(row, "NrWierszaFa"),
            "name": _text(row, "P_7"),
            "unit": _text(row, "P_8A"),
            "quantity": _text(row, "P_8B"),
            "unit_net_price": _text(row, "P_9A"),
            "net_value": _text(row, "P_11"),
            "vat_rate": _text(row, "P_12"),
        }
        for row in fa.iterfind(_qualified("FaWiersz"))
    ]


def _sum(values: list[str]) -> str:
    return str(sum((Decimal(value) for value in values), Decimal("0.00")))


def invoice_data(root: Any) -> Mapping[str, Any]:
    """`Invoice` input from a plain FA(3) document (after `unsupported_variant` is None).

    Values are element texts (strings); `Invoice.model_validate` converts and checks them.
    """
    fa = root.find(_qualified("Fa"))
    issue_date = _text(fa, "P_1")
    rate_totals = _rate_totals(fa)
    adnotacje = fa.find(_qualified("Adnotacje"))
    exemption_basis = None
    if adnotacje is not None:
        exemption_basis = (
            _text(adnotacje, "Zwolnienie/P_19A")
            or _text(adnotacje, "Zwolnienie/P_19B")
            or _text(adnotacje, "Zwolnienie/P_19C")
        )
    return {
        "number": _text(fa, "P_2"),
        "issue_date": issue_date,
        "sale_date": _sale_date(fa, issue_date),
        "place_of_issue": _text(fa, "P_1M"),
        "currency": _text(fa, "KodWaluty"),
        "seller": _party(root.find(_qualified("Podmiot1"))),
        "buyer": _party(root.find(_qualified("Podmiot2"))),
        "lines": _lines(fa),
        "rate_totals": rate_totals,
        "total_net": _sum([total["net"] for total in rate_totals]),
        "total_vat": _sum([total["vat"] for total in rate_totals]),
        "total_gross": _text(fa, "P_15"),
        "payment": _payment(fa),
        "exemption_basis": exemption_basis,
    }
