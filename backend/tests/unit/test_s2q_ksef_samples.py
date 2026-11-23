"""The KSeF extractor on the 26 official MF samples, judged independently of the extractor.

The expected outcome of each sample comes from `FIELD_MAP.md` section 11 ("Variants the
system will NOT support, and how to detect them"), applied here by a small classifier that
reads the XML with lxml and shares no code with `extraction.ksef.variants`. The table
`STRICT` below is the result of running that classifier by hand over the 26 files; the
test recomputes it, so the two cannot drift apart.

Five samples (1, 9, 24, 25, 26) are extracted by the implementation. By section 11 only
sample 1 is a plain invoice: 9 has a JST buyer (`Podmiot2/JST` = 1), 24 and 25 carry an
attachment (`Zalacznik`) and an extra settlement (`Rozliczenie`), 26 an extra settlement.
The implementation tolerates these on purpose (see the docstring of `variants.py`), which
contradicts the table, so those four are marked `xfail(strict=True)` as a decision for the
owner of the plan, not as a crash.
"""

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from lxml import etree

from digital_mailroom.extraction.ksef import (
    Extracted,
    KsefXmlExtractor,
    Unsupported,
    UnsupportedVariant,
)

OFFICIAL = Path(__file__).parents[1] / "fixtures/ksef/official"
NS = {"f": "http://crd.gov.pl/wzor/2025/06/25/13775/"}
V = UnsupportedVariant

# Section 11 rows that `UnsupportedVariant` has no member for.
UNMAPPED = "unmapped"


def _root(number: int) -> Any:
    return etree.parse(str(OFFICIAL / f"FA_3_Przyklad_{number}.xml")).getroot()


def _x(root: Any, path: str) -> list[str]:
    return [str(e.text or "").strip() for e in root.xpath(path, namespaces=NS)]


def _has(root: Any, path: str) -> bool:
    return bool(root.xpath(path, namespaces=NS))


def section_11(root: Any) -> UnsupportedVariant | str | None:
    """The first row of FIELD_MAP section 11 that hits, in table order (None: plain)."""
    kind = (_x(root, "//f:Fa/f:RodzajFaktury") or [""])[0]
    if kind.startswith("KOR") or any(
        _has(root, f"//f:Fa/f:{e}") for e in ("DaneFaKorygowanej", "PrzyczynaKorekty", "TypKorekty")
    ):
        return V.CORRECTION
    if (
        kind == "ZAL"
        or _has(root, "//f:Fa/f:Zamowienie")
        or _has(root, "//f:Fa/f:ZaliczkaCzesciowa")
    ):
        return V.ADVANCE
    if kind == "ROZ" or _has(root, "//f:Fa/f:FakturaZaliczkowa"):
        return V.SETTLEMENT
    if kind == "UPR":
        return V.SIMPLIFIED
    if _x(root, "//f:Fa/f:KodWaluty") != ["PLN"] or _has(root, "//f:Fa/f:KursWalutyZ"):
        return V.FOREIGN_CURRENCY
    if _x(root, "//f:PMarzy/f:P_PMarzy") == ["1"] or _has(root, "//f:Fa/f:P_13_11"):
        return V.MARGIN_SCHEME
    if _x(root, "//f:Adnotacje/f:P_18") == ["1"] or "oo" in _x(root, "//f:FaWiersz/f:P_12"):
        return V.REVERSE_CHARGE
    if _x(root, "//f:Adnotacje/f:P_18A") == ["1"]:
        return V.SPLIT_PAYMENT
    if _x(root, "//f:Adnotacje/f:P_16") == ["1"]:
        return V.CASH_ACCOUNTING
    if _x(root, "//f:Adnotacje/f:P_17") == ["1"]:
        return V.SELF_BILLING
    if _x(root, "//f:NoweSrodkiTransportu/f:P_22") == ["1"]:
        return V.NEW_MEANS_OF_TRANSPORT
    if _x(root, "//f:Adnotacje/f:P_23") == ["1"]:
        return V.TRIANGULAR
    rates = _x(root, "//f:FaWiersz/f:P_12")
    if any(r in rates for r in ("0 WDT", "0 EX", "np I", "np II")) or any(
        _has(root, f"//f:Fa/f:{e}") for e in ("P_13_6_2", "P_13_6_3", "P_13_8", "P_13_9")
    ):
        return V.CROSS_BORDER
    if _has(root, "//f:FaWiersz/f:P_12_XII") or _has(root, "//f:Fa/f:P_13_5"):
        return V.SPECIAL_PROCEDURE
    if any(r in rates for r in ("4", "3")) or _has(root, "//f:Fa/f:P_13_4"):
        return V.TAXI_LUMP_SUM
    if not _has(root, "//f:Podmiot2/f:DaneIdentyfikacyjne/f:NIP"):
        return V.BUYER_WITHOUT_NIP
    if _x(root, "//f:Podmiot2/f:JST") == ["1"] or _x(root, "//f:Podmiot2/f:GV") == ["1"]:
        return UNMAPPED  # "JST / VAT group routing"
    if _has(root, "//f:Zalacznik"):
        return UNMAPPED  # "Attachment"
    if _has(root, "//f:Fa/f:Rozliczenie"):
        return UNMAPPED  # "Extra settlement"
    if _has(root, "//f:FaWiersz/f:P_9B") or _has(root, "//f:FaWiersz/f:P_11A"):
        return V.GROSS_PRICING
    return None


# The classifier's verdicts, written out so a reader sees the table without running it.
STRICT: dict[int, UnsupportedVariant | str | None] = {
    1: None,
    **dict.fromkeys((2, 3, 5, 6, 7, 11, 12, 13, 18), V.CORRECTION),
    4: UNMAPPED,  # a wholesale invoice with Rozliczenie (and a P_10 discount, not in the table)
    **dict.fromkeys((8, 19), V.MARGIN_SCHEME),
    9: UNMAPPED,  # JST buyer
    10: V.ADVANCE,
    **dict.fromkeys((14, 17), V.SETTLEMENT),
    **dict.fromkeys((15, 16), V.SIMPLIFIED),
    **dict.fromkeys((20, 21, 22, 23), V.FOREIGN_CURRENCY),
    24: UNMAPPED,  # attachment
    25: UNMAPPED,  # attachment
    26: UNMAPPED,  # extra settlement (a 5 PLN deposit: amount payable 36.50, gross 31.50)
}
TOLERATED = {
    9: "JST buyer (Podmiot2/JST = 1)",
    24: "attachment (Zalacznik) and extra settlement (Rozliczenie)",
    25: "attachment (Zalacznik) and extra settlement (Rozliczenie)",
    26: "extra settlement (Rozliczenie: DoZaplaty 36.50 against P_15 31.50)",
}


def test_the_classifier_reproduces_the_hand_checked_table() -> None:
    assert {n: section_11(_root(n)) for n in range(1, 27)} == STRICT


def test_the_samples_are_the_26_official_files() -> None:
    assert sorted(int(p.stem.rsplit("_", 1)[1]) for p in OFFICIAL.glob("FA_3_Przyklad_*.xml")) == (
        list(range(1, 27))
    )


@pytest.mark.parametrize(
    "number",
    [
        pytest.param(
            n,
            marks=pytest.mark.xfail(
                strict=True,
                reason=f"BUG: FIELD_MAP section 11 does not support {TOLERATED[n]}, but "
                "the extractor extracts the sample (tolerated on purpose in variants.py)",
            ),
        )
        if n in TOLERATED
        else n
        for n in range(1, 27)
    ],
)
def test_outcome_follows_field_map_section_11(number: int) -> None:
    expected = STRICT[number]
    result = KsefXmlExtractor().extract((OFFICIAL / f"FA_3_Przyklad_{number}.xml").read_bytes())
    if expected is None:
        assert isinstance(result, Extracted), result
    else:
        assert isinstance(result, Unsupported), result
        if expected != UNMAPPED:
            assert result.variant.reason is expected


def test_exactly_the_samples_the_implementer_reported_are_extracted() -> None:
    extractor = KsefXmlExtractor()
    extracted = [
        n
        for n in range(1, 27)
        if isinstance(
            extractor.extract((OFFICIAL / f"FA_3_Przyklad_{n}.xml").read_bytes()), Extracted
        )
    ]
    assert extracted == [1, 9, 24, 25, 26]


@pytest.mark.parametrize("number", [1, 9, 24, 25, 26])
def test_extracted_values_are_the_ones_in_the_xml(number: int) -> None:
    root = _root(number)
    result = KsefXmlExtractor().extract((OFFICIAL / f"FA_3_Przyklad_{number}.xml").read_bytes())
    assert isinstance(result, Extracted)
    invoice = result.invoice
    assert invoice.number == _x(root, "//f:Fa/f:P_2")[0]
    assert invoice.issue_date.isoformat() == _x(root, "//f:Fa/f:P_1")[0]
    assert invoice.seller.nip == _x(root, "//f:Podmiot1/f:DaneIdentyfikacyjne/f:NIP")[0]
    assert invoice.buyer.nip == _x(root, "//f:Podmiot2/f:DaneIdentyfikacyjne/f:NIP")[0]
    assert invoice.total_gross == Decimal(_x(root, "//f:Fa/f:P_15")[0])
    assert len(invoice.lines) == len(root.xpath("//f:Fa/f:FaWiersz", namespaces=NS))
    assert invoice.currency == "PLN"
    names = _x(root, "//f:Fa/f:FaWiersz/f:P_7")
    assert [line.name for line in invoice.lines] == [" ".join(n.split()) for n in names]


def test_sample_26_extracted_without_its_amount_payable() -> None:
    """The extracted record has nowhere to keep `DoZaplata` (36.50) next to gross 31.50."""
    result = KsefXmlExtractor().extract((OFFICIAL / "FA_3_Przyklad_26.xml").read_bytes())
    assert isinstance(result, Extracted)
    dumped = result.invoice.model_dump(mode="json")
    assert "36.5" not in repr(dumped)
    assert dumped["total_gross"] == "31.50"
