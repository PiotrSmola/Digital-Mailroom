"""The KSeF FA(3) extractor on the 26 official MF samples and on edited copies of them.

In scope (plain domestic VAT invoices in PLN): 1, 9, 24, 25. They become `Invoice`s the
consistency rules accept; every other sample gets the one reason FIELD_MAP section 11
gives for it (the first check that hits decides). 4 and 26 have an extra settlement
(`Rozliczenie`) that changes the amount payable: `settlement_adjustment`.
"""

from pathlib import Path

import pytest

from digital_mailroom.domain.rules.consistency import consistency_problems
from digital_mailroom.domain.types.invoice import PaymentForm, VatRate
from digital_mailroom.extraction.ksef import (
    Extracted,
    KsefXmlExtractor,
    NotKsef,
    SchemaInvalid,
    Unsupported,
    UnsupportedVariant,
)

OFFICIAL_DIR = Path(__file__).parents[1] / "fixtures/ksef/official"
V = UnsupportedVariant

# Sample -> expected reason (None: extracted).
EXPECTED: dict[int, UnsupportedVariant | None] = {
    1: None,
    2: V.CORRECTION,
    3: V.CORRECTION,
    4: V.SETTLEMENT_ADJUSTMENT,  # DoZaplaty 63279.92, P_15 64279.92 (and a P_10)
    5: V.CORRECTION,
    6: V.CORRECTION,
    7: V.CORRECTION,
    8: V.MARGIN_SCHEME,
    9: None,
    10: V.ADVANCE,
    11: V.CORRECTION,
    12: V.CORRECTION,
    13: V.CORRECTION,
    14: V.SETTLEMENT,
    15: V.SIMPLIFIED,
    16: V.SIMPLIFIED,
    17: V.SETTLEMENT,
    18: V.CORRECTION,
    19: V.MARGIN_SCHEME,
    20: V.FOREIGN_CURRENCY,
    21: V.FOREIGN_CURRENCY,
    22: V.FOREIGN_CURRENCY,
    23: V.FOREIGN_CURRENCY,
    24: None,
    25: None,
    26: V.SETTLEMENT_ADJUSTMENT,  # a deposit: DoZaplaty 36.5, P_15 31.5
}


def _xml(number: int) -> bytes:
    return (OFFICIAL_DIR / f"FA_3_Przyklad_{number}.xml").read_bytes()


def _extract(xml: bytes) -> object:
    return KsefXmlExtractor().extract(xml)


def test_the_table_covers_all_26_samples() -> None:
    assert sorted(EXPECTED) == list(range(1, 27))
    assert len(list(OFFICIAL_DIR.glob("FA_3_Przyklad_*.xml"))) == 26


@pytest.mark.parametrize(("number", "reason"), sorted(EXPECTED.items()))
def test_official_sample(number: int, reason: UnsupportedVariant | None) -> None:
    result = _extract(_xml(number))
    if reason is None:
        assert isinstance(result, Extracted), result
        assert consistency_problems(result.invoice) == []
    else:
        assert isinstance(result, Unsupported), result
        assert result.variant.reason is reason
        assert result.variant.params()["reason"] == reason.value


def test_sample_1_paid_with_sale_date_and_one_grosz_gross() -> None:
    result = _extract(_xml(1))
    assert isinstance(result, Extracted)
    invoice = result.invoice
    assert (invoice.number, str(invoice.issue_date), str(invoice.sale_date)) == (
        "FV2026/02/150",
        "2026-02-15",
        "2026-01-27",
    )
    assert invoice.payment.paid
    assert str(invoice.payment.payment_date) == "2026-01-27"
    assert invoice.payment.form is PaymentForm.TRANSFER
    assert str(invoice.total_gross) == "2051.00"
    assert [t.rate for t in invoice.rate_totals] == [VatRate.RATE_23, VatRate.RATE_5]


def test_sample_9_period_sale_date_and_exemption() -> None:
    result = _extract(_xml(9))
    assert isinstance(result, Extracted)
    invoice = result.invoice
    assert str(invoice.sale_date) == "2026-01-01"  # OkresFa/P_6_Do
    assert invoice.exemption_basis == "art. 43 ust. 1 pkt 37 ustawy VAT"
    assert invoice.payment.bank_account == "73111111111111111111111111"


@pytest.mark.parametrize("number", [24, 25])
def test_utility_bills_without_quantities(number: int) -> None:
    result = _extract(_xml(number))
    assert isinstance(result, Extracted)
    for line in result.invoice.lines:
        assert (line.unit, line.quantity, line.unit_net_price) == (None, None, None)


def _without_settlement(number: int) -> bytes:
    text = _xml(number).decode("utf-8")
    start, end = text.index("<Rozliczenie>"), text.index("</Rozliczenie>") + len("</Rozliczenie>")
    return (text[:start] + text[end:]).encode("utf-8")


def test_sample_26_without_payment_block() -> None:
    result = _extract(_without_settlement(26))
    assert isinstance(result, Extracted)
    assert result.invoice.payment.model_dump() == {
        "due_date": None,
        "form": None,
        "bank_account": None,
        "paid": False,
        "payment_date": None,
    }


# ------------------------------------------------------------------ edited samples


def _edit(number: int, old: str, new: str) -> bytes:
    text = _xml(number).decode("utf-8")
    assert old in text, old
    return text.replace(old, new, 1).encode("utf-8")


@pytest.mark.parametrize(
    ("old", "new", "reason", "element"),
    [
        ("<P_16>2</P_16>", "<P_16>1</P_16>", V.CASH_ACCOUNTING, "Fa/Adnotacje/P_16"),
        ("<P_17>2</P_17>", "<P_17>1</P_17>", V.SELF_BILLING, "Fa/Adnotacje/P_17"),
        ("<P_18>2</P_18>", "<P_18>1</P_18>", V.REVERSE_CHARGE, "Fa/Adnotacje/P_18"),
        ("<P_18A>2</P_18A>", "<P_18A>1</P_18A>", V.SPLIT_PAYMENT, "Fa/Adnotacje/P_18A"),
        ("<P_23>2</P_23>", "<P_23>1</P_23>", V.TRIANGULAR, "Fa/Adnotacje/P_23"),
        (
            "<KodWaluty>PLN</KodWaluty>",
            "<KodWaluty>EUR</KodWaluty>",
            V.FOREIGN_CURRENCY,
            "Fa/KodWaluty",
        ),
        (
            "<RodzajFaktury>VAT</RodzajFaktury>",
            "<RodzajFaktury>KOR</RodzajFaktury>",
            V.CORRECTION,
            "Fa/RodzajFaktury",
        ),
        ("<P_12>23</P_12>", "<P_12>22</P_12>", V.HISTORICAL_VAT_RATE, "Fa/FaWiersz/P_12"),
    ],
)
def test_edited_sample_1_is_unsupported(
    old: str, new: str, reason: UnsupportedVariant, element: str
) -> None:
    result = _extract(_edit(1, old, new))
    assert isinstance(result, Unsupported), result
    assert (result.variant.reason, result.variant.element) == (reason, element)


def test_a_settlement_that_leaves_the_amount_payable_is_tolerated() -> None:
    """Sample 24: zero charges and deductions, `DoZaplaty` equal to `P_15` (53.63)."""
    assert "<DoZaplaty>53.63</DoZaplaty>" in _xml(24).decode("utf-8")
    assert isinstance(_extract(_xml(24)), Extracted)


@pytest.mark.parametrize(
    ("old", "new", "element"),
    [
        (
            "<DoZaplaty>53.63</DoZaplaty>",
            "<DoZaplaty>50.00</DoZaplaty>",
            "Fa/Rozliczenie/DoZaplaty",
        ),
        (
            "<DoZaplaty>53.63</DoZaplaty>",
            "<DoRozliczenia>3.00</DoRozliczenia>",
            "Fa/Rozliczenie/DoRozliczenia",
        ),
        (  # charges (the first `Kwota` is the interest charge) without a stated result
            "<Kwota>0.00</Kwota>",
            "<Kwota>4.00</Kwota>",
            "Fa/Rozliczenie",
        ),
    ],
)
def test_a_settlement_that_changes_the_amount_payable_is_unsupported(
    old: str, new: str, element: str
) -> None:
    xml = _edit(24, old, new)
    if element == "Fa/Rozliczenie":
        xml = xml.replace(b"<DoZaplaty>53.63</DoZaplaty>", b"")
    result = _extract(xml)
    assert isinstance(result, Unsupported), result
    assert (result.variant.reason, result.variant.element) == (V.SETTLEMENT_ADJUSTMENT, element)


def test_a_zero_discount_is_tolerated() -> None:
    xml = _edit(1, "<P_11>", "<P_10>0</P_10><P_11>")
    assert isinstance(_extract(xml), Extracted)


def test_another_structure_version_is_not_fa3() -> None:
    xml = _edit(1, 'wersjaSchemy="1-0E"', 'wersjaSchemy="1-0D"')
    result = _extract(xml)
    assert isinstance(result, Unsupported)
    assert result.variant.reason is V.NOT_FA3


def test_a_foreign_namespace_is_not_fa3() -> None:
    xml = _xml(1).replace(b"http://crd.gov.pl/wzor/2025/06/25/13775/", b"urn:other")
    result = _extract(xml)
    assert isinstance(result, Unsupported)
    assert result.variant.reason is V.NOT_FA3


def test_schema_invalid_plain_invoice() -> None:
    xml = _edit(1, "<P_2>", "<Nieznany>x</Nieznany><P_2>")
    result = _extract(xml)
    assert isinstance(result, SchemaInvalid)
    assert result.problems


def _paid_in_instalments(marker: str) -> bytes:
    """Sample 1 with its payment at issue replaced by two instalments (`marker` 1 or 2)."""
    xml = _edit(1, "<Zaplacono>1</Zaplacono>", _instalments(marker))
    return xml.replace(b"<DataZaplaty>2026-01-27</DataZaplaty>", b"", 1)


def _instalments(marker: str) -> str:
    return (
        f"<ZnacznikZaplatyCzesciowej>{marker}</ZnacznikZaplatyCzesciowej>"
        "<ZaplataCzesciowa><KwotaZaplatyCzesciowej>1000</KwotaZaplatyCzesciowej>"
        "<DataZaplatyCzesciowej>2026-01-20</DataZaplatyCzesciowej></ZaplataCzesciowa>"
        "<ZaplataCzesciowa><KwotaZaplatyCzesciowej>51</KwotaZaplatyCzesciowej>"
        "<DataZaplatyCzesciowej>2026-01-29</DataZaplatyCzesciowej></ZaplataCzesciowa>"
    )


def test_a_partly_paid_invoice_is_unsupported() -> None:
    """Partly paid (marker 1): `Invoice` holds only paid or unpaid; never extracted."""
    result = _extract(_paid_in_instalments("1"))
    assert isinstance(result, Unsupported), result
    assert result.variant.params() == {
        "reason": "partial_payment",
        "element": "Fa/Platnosc/ZnacznikZaplatyCzesciowej",
        "value": "1",
    }


def test_an_invoice_paid_in_instalments_is_paid() -> None:
    result = _extract(_paid_in_instalments("2"))
    assert isinstance(result, Extracted), result
    assert result.invoice.payment.paid
    assert str(result.invoice.payment.payment_date) == "2026-01-29"


def test_a_structural_variant_outranks_partial_payment() -> None:
    # Sample 8 is partly paid too, but a margin-scheme invoice first.
    assert "<ZnacznikZaplatyCzesciowej>1<" in _xml(8).decode("utf-8")
    result = _extract(_xml(8))
    assert isinstance(result, Unsupported)
    assert result.variant.reason is V.MARGIN_SCHEME


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("<RodzajFaktury>VAT</RodzajFaktury>", ""),
        ("<KodWaluty>PLN</KodWaluty>", ""),
    ],
    ids=["no_RodzajFaktury", "no_KodWaluty"],
)
def test_fa3_without_a_required_variant_element_is_schema_invalid(old: str, new: str) -> None:
    """Not `not_fa3` or `foreign_currency`: the header says FA(3), the schema says what
    is missing."""
    result = _extract(_edit(1, old, new))
    assert isinstance(result, SchemaInvalid), result
    assert result.problems


def test_fa3_without_fa_is_schema_invalid() -> None:
    text = _xml(1).decode("utf-8")
    start, end = text.index("<Fa>"), text.index("</Fa>") + len("</Fa>")
    result = _extract((text[:start] + text[end:]).encode("utf-8"))
    assert isinstance(result, SchemaInvalid), result


@pytest.mark.parametrize(
    "xml",
    [b"not xml at all", b"<a><b></a>", b'<!DOCTYPE x [<!ENTITY e "x">]><Faktura/>', b"<Other/>"],
)
def test_not_ksef(xml: bytes) -> None:
    assert isinstance(_extract(xml), NotKsef)
