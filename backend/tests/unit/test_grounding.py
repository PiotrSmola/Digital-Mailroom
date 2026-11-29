"""Grounding: normalisers per field kind, short values near their label or row, OCR
tolerance, and the evidence offsets in the original text (`extraction.grounding`)."""

from typing import Any

import pytest

from digital_mailroom.extraction import normalizers
from digital_mailroom.extraction.grounding import (
    INVOICE_FIELDS,
    FieldKind,
    FieldSpec,
    Grounding,
    ground_fields,
)


def ground(path: str, value: Any, text: str, *, ocr: bool = False) -> Grounding:
    """Ground one field (with its registry spec) given as a dotted path."""
    data: dict[str, Any] = {}
    target = data
    parts = path.split(".")
    for part in parts[:-1]:
        target = target.setdefault(part, {})
    target[parts[-1]] = value
    return ground_fields(data, text, ocr=ocr)[path]


# ---------------------------------------------------------------- the plan's examples


@pytest.mark.parametrize(
    "text",
    [
        "Data wystawienia: 12.03.2026",
        "Data wystawienia: 12.03.26 r.",
        "wystawiono 12 marca 2026",
        "issued 2026-03-12",
        "12/03/2026",
        "12-03-2026",
        "12 III 2026",
    ],
)
def test_dates_in_any_polish_spelling_are_grounded(text: str) -> None:
    assert ground("issue_date", "2026-03-12", text).grounded


@pytest.mark.parametrize("text", ["Data: 13.03.2026", "Data: 112.03.2026", "12.03.2025"])
def test_another_date_is_not(text: str) -> None:
    assert not ground("issue_date", "2026-03-12", text).grounded


@pytest.mark.parametrize(
    "text", ["Razem: 1 234,50 zł", "1.234,50 PLN", "kwota 1234,50", "1234.50", "1,234.50"]
)
def test_amounts_with_any_separators_are_grounded(text: str) -> None:
    assert ground("total_gross", "1234.50", text).grounded


@pytest.mark.parametrize(
    "text",
    [
        "Razem: 11 234,50",  # a longer number
        "Razem: 1 234,55",
        "Razem: 12 34,50",  # a separator inside a group of three
        "Razem: 123450",  # no separator: only OCR drops it
    ],
)
def test_amounts_are_not_found_inside_other_numbers(text: str) -> None:
    assert not ground("total_gross", "1234.50", text).grounded


def test_ocr_amounts_may_lack_the_decimal_separator() -> None:
    assert ground("total_gross", "10254.00", "Razem 1025400", ocr=True).grounded
    assert ground("total_gross", "10254.00", "Razem 10 254 00", ocr=True).grounded
    assert not ground("total_gross", "10254.00", "Razem 1025400", ocr=False).grounded


def test_an_amount_is_not_part_of_a_grouped_amount() -> None:
    data = {"rate_totals": [{"net": "4060.00"}], "total_net": "60.00"}
    result = ground_fields(data, "Razem 4 060,00", ocr=False)
    assert result["rate_totals[0].net"].grounded
    assert not result["total_net"].grounded


@pytest.mark.parametrize(
    "text", ["NIP: 123-456-32-18", "NIP 1234563218", "NIP: PL1234563218", "NIP 123 456 32 18"]
)
def test_nip_with_or_without_separators_or_pl(text: str) -> None:
    assert ground("seller.nip", "1234563218", text).grounded


def test_nip_inside_a_longer_number_is_not_grounded() -> None:
    assert not ground("seller.nip", "1234563218", "konto 112345632189").grounded


@pytest.mark.parametrize(
    "text",
    [
        "Numer rachunku: 61 1090 1014 0000 0712 1981 2874",
        "PL61109010140000071219812874",
        "61-1090-1014-0000-0712-1981-2874",
    ],
)
def test_bank_account_grouped_or_not(text: str) -> None:
    assert ground("payment.bank_account", "61109010140000071219812874", text).grounded


@pytest.mark.parametrize(
    ("value", "text"),
    [
        ("Biuro Kosiec sp. z o.o.", "BIURO KOSIEC Spółka z ograniczoną odpowiedzialnością"),
        ("Biuro Kosiec spółka z ograniczoną odpowiedzialnością", "Biuro Kosiec sp. z o. o."),
        ("Biuro Kosiec Sp. z o.o.", "Biuro  Kosiec\nsp.z o.o."),
        ("Ubezpieczenia Budzyń S.A.", "Ubezpieczenia Budzyń Spółka Akcyjna"),
        ("Ubezpieczenia Budzyń spółka akcyjna", "UBEZPIECZENIA BUDZYŃ SA"),
        ("Dom Lazarek sp.j.", "Dom Lazarek spółka jawna"),
        ("Dom Lazarek sp. k.", "Dom Lazarek spółka komandytowa"),
        ("Catering Sołek s.c.", "Catering Sołek spółka cywilna"),
    ],
)
def test_company_names_unify_the_legal_form(value: str, text: str) -> None:
    assert ground("seller.name", value, text).grounded


def test_a_different_legal_form_is_not_the_same_company() -> None:
    assert not ground("seller.name", "Biuro Kosiec sp. z o.o.", "Biuro Kosiec S.A.").grounded


def test_a_lone_short_value_is_not_grounded_without_its_label() -> None:
    # The rate `23` and the VAT `0.00` occur in the text, but not after their labels or
    # in their row: found by chance, so not grounded.
    text = "Ul. Długa 23\nKod 00-230\nkwota 0,00 zł w tekście bez etykiety\n23%"
    result = ground_fields(
        {"lines": [{"name": "Usługa szkoleniowa", "vat_rate": "23"}], "total_vat": "0.00"},
        text,
        ocr=False,
    )
    assert not result["lines[0].vat_rate"].grounded
    assert result["lines[0].vat_rate"].short
    assert not result["total_vat"].grounded


def test_short_values_are_grounded_in_their_row_or_after_their_label() -> None:
    text = (
        "Lp. Nazwa J.m. Ilość Cena Wartość Stawka\n"
        "1 Usługa szkoleniowa godz. 2 150,00 300,00 23%\n"
        "2 Podręcznik szt. 3 10,00 30,00 5%\n"
        "Razem 330,00 0,00 330,00"
    )
    data: dict[str, Any] = {
        "lines": [
            {
                "position": 1,
                "name": "Usługa szkoleniowa",
                "unit": "godz.",
                "quantity": "2",
                "vat_rate": "23",
            },
            {"position": 2, "name": "Podręcznik", "unit": "szt.", "quantity": "3", "vat_rate": "5"},
        ],
        "total_vat": "0.00",
    }
    result = ground_fields(data, text, ocr=False)
    assert all(grounding.grounded for grounding in result.values()), result
    # A row's window ends where the next row begins: line 1 is not rate 5 %.
    data["lines"][0]["vat_rate"] = "5"
    data["lines"][0]["quantity"] = "3"
    result = ground_fields(data, text, ocr=False)
    assert not result["lines[0].vat_rate"].grounded
    assert not result["lines[0].quantity"].grounded


# ----------------------------------------------------------------- the source text


def test_pdfium_line_break_hyphen_and_whitespace_do_not_matter() -> None:
    text = "Kowalska\ufffe\nNowakowska\nFV/12/11/\n2026"
    assert ground("seller.name", "Kowalska-Nowakowska", text).grounded
    assert ground("number", "FV/12/11/2026", text).grounded


def test_a_number_is_a_whole_token() -> None:
    assert not ground("number", "12/2026", "Faktura FV/12/2026").grounded
    assert ground("number", "FV/12/2026", "Faktura nr FV/12/2026.").grounded


def test_evidence_points_into_the_original_text() -> None:
    text = "Sprzedawca:\u2060 Biuro\u00a0Kosiec Spółka z ograniczoną odpowiedzialnością, NIP"
    result = ground("seller.name", "Biuro Kosiec sp. z o.o.", text)
    assert result.evidence is not None
    assert result.evidence.text == "Biuro\u00a0Kosiec Spółka z ograniczoną odpowiedzialnością"
    assert text[result.evidence.start : result.evidence.end] == result.evidence.text


def test_ocr_tolerates_lost_diacritics_and_wrapped_names() -> None:
    text = "1 Ubezpieczenie sprzetu elektronicznego - polisa usl. 1 2 060,00 zw\nroczna"
    value = "Ubezpieczenie sprzętu elektronicznego \u2013 polisa roczna"
    assert ground("exemption_basis", value, text, ocr=True).grounded
    assert not ground("exemption_basis", value, text, ocr=False).grounded


def test_without_source_text_nothing_is_grounded() -> None:
    for text in (None, "", "   \n"):
        result = ground_fields({"number": "FV/1/2026", "total_net": "10.00"}, text, ocr=True)
        assert {g.grounded for g in result.values()} == {False}
        assert {g.groundable for g in result.values()} == {True}


def test_judgement_fields_are_not_groundable() -> None:
    fields = {**INVOICE_FIELDS, "category": FieldSpec(FieldKind.JUDGEMENT)}
    result = ground_fields({"category": "training"}, "training", ocr=False, fields=fields)
    assert not result["category"].groundable
    assert not result["category"].grounded


# --------------------------------------------------------------- special kinds


def test_currency_pln_unless_another_currency_is_named() -> None:
    assert ground("currency", "PLN", "Razem do zapłaty: 4 010,00 PLN").grounded
    assert ground("currency", "PLN", "Słownie: cztery tysiące złotych").grounded
    assert not ground("currency", "PLN", "Razem: 100,00 EUR (430,00 PLN)").grounded


def test_country_pl_from_the_postal_code_of_a_grounded_address() -> None:
    party = {"name": "Biuro Kosiec", "address_line2": "52-906 Lublin", "country_code": "PL"}
    result = ground_fields({"seller": party}, "Biuro Kosiec\n52-906 Lublin", ocr=False)
    assert result["seller.country_code"].grounded
    result = ground_fields({"seller": party}, "Biuro Kosiec\nLublin", ocr=False)
    assert not result["seller.country_code"].grounded


def test_payment_form_and_paid_state_from_their_words() -> None:
    text = "Forma płatności: przelew\nTermin płatności: 07.10.2026"
    data = {"payment": {"form": "6", "paid": False}}
    result = ground_fields(data, text, ocr=False)
    assert result["payment.form"].grounded and result["payment.paid"].grounded
    data = {"payment": {"form": "1", "paid": True}}
    result = ground_fields(data, text, ocr=False)
    assert not result["payment.form"].grounded and not result["payment.paid"].grounded


def test_significant_length_counts_letters_and_digits() -> None:
    assert normalizers.significant_length("0.00") == 3
    assert normalizers.significant_length("szt.") == 3
    assert normalizers.significant_length("1 234,50") == 6


def test_normalize_keeps_a_map_to_the_original() -> None:
    norm = normalizers.normalize("A\u00a0 B\u2013C\r\n\nd")
    assert norm.text == "a b-c\nd"
    assert [norm.origin[i] for i in range(len(norm.text))] == [0, 2, 3, 4, 5, 8, 9]
