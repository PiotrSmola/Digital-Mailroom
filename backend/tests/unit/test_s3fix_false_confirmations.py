"""Regression tests for the stage-3 review: wrong values that used to be confirmed.

A value printed somewhere in the text is not yet the right value. The review found wrong
readings that grounding confirmed and the validate stage then approved: another row's
amounts (row integrity), "paid" from words that paid and unpaid invoices both print,
values in another role's place (a date under another label, the buyer's NIP as the
seller's, a second account), and `zw` read as `0 KR` (vouched for by arithmetic that
gives 0 VAT either way). The cases are the reviewer's probes (`probe1`, `probe6`).
"""

import copy
from datetime import date
from typing import Any

import pytest

from digital_mailroom.domain.document import FieldState
from digital_mailroom.domain.organization import ORGANIZATION_NIP
from digital_mailroom.domain.rules.consistency import ConsistencyCheck
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.extraction.grounding import Grounding, ground_fields
from digital_mailroom.pipeline.contracts import Finding
from digital_mailroom.pipeline.stages.validate import field_state_findings, rule_findings


def ground(data: dict[str, Any], text: str, *, ocr: bool = False) -> dict[str, Grounding]:
    return ground_fields(data, text, ocr=ocr)


# ------------------------------------------------------------- probe 1: single fields


@pytest.mark.parametrize(
    "text", ["Faktura FV/3/2026\nRazem 100,00", "Data wystawienia: 2026-03-12"]
)
def test_a_short_ocr_amount_is_not_found_in_a_year(text: str) -> None:
    # `20.26` without its decimal separator is `2026`: a year, not an amount.
    assert not ground({"total_vat": "20.26"}, text, ocr=True)["total_vat"].grounded


@pytest.mark.parametrize(
    ("text", "grounded"),
    [
        ("kwota 20,26 zł", True),  # printed with its separator: anywhere
        ("Razem VAT: 20 26", True),  # separator read as a space: after its label
        ("kwota 20 26 zł", False),  # ... but not anywhere
        ("Razem VAT: 2026", False),  # separator lost: never for a short amount
    ],
)
def test_ocr_spellings_of_a_short_amount(text: str, grounded: bool) -> None:
    assert ground({"total_vat": "20.26"}, text, ocr=True)["total_vat"].grounded is grounded


def test_a_long_ocr_amount_may_lose_its_separator_anywhere() -> None:
    assert ground({"rate_totals": [{"net": "10254.00"}]}, "x 1025400 y", ocr=True)[
        "rate_totals[0].net"
    ].grounded


def test_an_integer_after_a_label_is_not_a_short_amount() -> None:
    # `100 szt` is a quantity, not `1,00` with its comma lost.
    assert not ground({"total_vat": "1.00"}, "Razem: 100 szt", ocr=True)["total_vat"].grounded


def test_a_date_under_another_dates_label_is_contradicted() -> None:
    text = "Data wystawienia: 12.03.2026\nTermin płatności: 26.03.2026"
    data = {"issue_date": "2026-03-12", "payment": {"due_date": "2026-03-12"}}
    result = ground(data, text)
    assert result["issue_date"].grounded
    assert not result["payment.due_date"].grounded
    assert result["payment.due_date"].contradicted


def test_date_labels_end_at_the_next_date_label() -> None:
    # Both dates fit in one 60-character window after "Data wystawienia": the window
    # ends where "Data sprzedaży" begins, so swapped dates are not confirmed.
    text = "Data wystawienia: 12.03.2026 nr FV/7 Data sprzedaży: 10.03.2026"
    swapped = ground({"issue_date": "2026-03-10", "sale_date": "2026-03-12"}, text)
    assert not swapped["issue_date"].grounded and not swapped["sale_date"].grounded
    right = ground({"issue_date": "2026-03-12", "sale_date": "2026-03-10"}, text)
    assert right["issue_date"].grounded and right["sale_date"].grounded


def test_a_date_without_its_label_lies_outside_the_other_labels() -> None:
    text = "Łódź, 12.03.2026\nTermin płatności: 26.03.2026"
    assert ground({"issue_date": "2026-03-12"}, text)["issue_date"].grounded
    result = ground({"issue_date": "2026-03-26"}, text)["issue_date"]
    assert not result.grounded and result.contradicted


def test_a_combined_issue_and_sale_date_label_grounds_both() -> None:
    text = "Data wystawienia/sprzedaży: 12.03.2026\nTermin płatności: 26.03.2026"
    result = ground({"issue_date": "2026-03-12", "sale_date": "2026-03-12"}, text)
    assert result["issue_date"].grounded and result["sale_date"].grounded


def test_swapped_nips_are_contradicted_and_not_vouched_for() -> None:
    text = "Sprzedawca: ABC NIP 725-180-11-26\nNabywca: XYZ NIP 526-025-02-74"
    data = {"seller": {"nip": "5260250274"}, "buyer": {"nip": "7251801126"}}
    result = ground(data, text)
    for path in ("seller.nip", "buyer.nip"):
        assert not result[path].grounded and result[path].contradicted, path
    # Both checksums pass, but a passed checksum does not move a NIP between parties.
    rules = [
        Finding(code=ConsistencyCheck.SELLER_NIP.value, passed=True),
        Finding(code=ConsistencyCheck.BUYER_NIP.value, passed=True),
    ]
    rows = field_state_findings(data, rules, from_xml=False, groundings=result)
    assert {row.field: row.field_state for row in rows} == {
        "seller.nip": FieldState.UNCERTAIN,
        "buyer.nip": FieldState.UNCERTAIN,
    }
    right = ground({"seller": {"nip": "7251801126"}, "buyer": {"nip": "5260250274"}}, text)
    assert right["seller.nip"].grounded and right["buyer.nip"].grounded


def test_letter_spaced_text_is_the_same_text() -> None:
    # Documented tolerance: whitespace inside a text value does not matter (a layout may
    # space or break it), so a letter-spaced heading still reads as the value.
    assert ground({"seller": {"name": "ABCD"}}, "A B C D")["seller.name"].grounded
    data = {"lines": [{"name": "Kurs BHP", "unit": "szt"}]}
    assert ground(data, "Kurs BHP s z t")["lines[0].unit"].grounded


def test_a_grouped_quantity_is_grounded() -> None:
    assert ground({"lines": [{"name": "X", "quantity": "1000"}]}, "1.000")[
        "lines[0].quantity"
    ].grounded


@pytest.mark.parametrize(
    ("text", "grounded"),
    [("kwota 100 zł", True), ("Kwota 100,00 EUR ... zł", False)],
)
def test_currency_pln_only_without_another_currency(text: str, grounded: bool) -> None:
    assert ground({"currency": "PLN"}, text)["currency"].grounded is grounded


@pytest.mark.parametrize(
    ("value", "text"),
    [("Kowalski S.A.", "Kowalski sa"), ("Kowalski Spółka Akcyjna", "Kowalski SA")],
)
def test_legal_forms_are_unified(value: str, text: str) -> None:
    assert ground({"seller": {"name": value}}, text)["seller.name"].grounded


# ------------------------------------------------------------------------- paid


def paid(value: bool, text: str, gross: str | None = "1291.50", *, ocr: bool = False) -> Grounding:
    data: dict[str, Any] = {"payment": {"paid": value}}
    if gross is not None:
        data["total_gross"] = gross
    return ground(data, text, ocr=ocr)["payment.paid"]


@pytest.mark.parametrize(
    "text",
    [
        "Razem do zapłaty: 1 291,50 PLN",
        "Termin płatności: 26.03.2026",
        "Pozostało do zapłaty: 50,00 zł",
        "Zapłacono: 0,00 zł\nDo zapłaty: 1 291,50 zł",
    ],
)
def test_unpaid_needs_an_amount_due_or_a_due_date(text: str) -> None:
    assert paid(False, text).grounded
    assert not paid(True, text).grounded


@pytest.mark.parametrize(
    "text",
    [
        "Zapłacono: 12.03.2026\nRazem brutto: 1 291,50 PLN\nDo zapłaty: 0,00 PLN",
        "Zapłacono: 1 291,50 zł",
        "Zapłacono przelewem 1 291,50 zł\nTermin płatności: 26.03.2026",
    ],
)
def test_paid_needs_nothing_left_to_pay_or_the_gross_paid(text: str) -> None:
    assert paid(True, text).grounded
    result = paid(False, text)
    assert not result.grounded and result.contradicted


@pytest.mark.parametrize(
    "text",
    [
        "Termin płatności: 7 dni",  # a due-date label without a date
        "Do zapłaty: 100 zł. Zapłacono: 0,00 zł",  # probe 1: paid=true on an unpaid invoice
        "Zapłacono: 500,00 zł\nDo zapłaty: 791,50 zł",  # a partial payment
        "Faktura opłacona",  # a paid word without an amount
    ],
)
def test_paid_true_is_not_grounded_by_words_alone(text: str) -> None:
    assert not paid(True, text).grounded


def test_unpaid_is_not_grounded_by_a_bare_due_date_label() -> None:
    assert not paid(False, "Termin płatności: 7 dni").grounded


def test_unpaid_is_contradicted_by_a_payment_date() -> None:
    # "Zapłacono" followed by anything but 0 says the invoice was paid.
    result = paid(False, "Zapłacono: 12.03.2026\nTermin płatności: 26.03.2026")
    assert not result.grounded


def test_paid_states_in_ocr_text() -> None:
    text = "Razem brutto: 12 392,82 PLN\nDo zaplaty: 0,00 PLN"
    assert paid(True, text, "12392.82", ocr=True).grounded
    assert paid(False, "Razem do zaplaty: 12392,82 PLN", "12392.82", ocr=True).grounded


# ---------------------------------------------------------------------- accounts

ACCOUNT = "61109010140000071219812874"
OTHER_ACCOUNT = "10723537802181567814549928"


def test_one_of_several_accounts_must_be_labelled() -> None:
    text = (
        "Numer rachunku: 61 1090 1014 0000 0712 1981 2874\n"
        "Dane nabywcy: 10 7235 3780 2181 5678 1454 9928"
    )
    right = ground({"payment": {"bank_account": ACCOUNT}}, text)["payment.bank_account"]
    assert right.grounded
    wrong = ground({"payment": {"bank_account": OTHER_ACCOUNT}}, text)["payment.bank_account"]
    assert not wrong.grounded and wrong.contradicted
    rules = [Finding(code=ConsistencyCheck.BANK_ACCOUNT.value, passed=True)]
    data = {"payment": {"bank_account": OTHER_ACCOUNT}}
    groundings = ground(data, text)
    rows = field_state_findings(data, rules, from_xml=False, groundings=groundings)
    assert [row.field_state for row in rows] == [FieldState.UNCERTAIN]


def test_a_single_account_needs_no_label() -> None:
    text = "Przelew na: 61 1090 1014 0000 0712 1981 2874"
    assert ground({"payment": {"bank_account": ACCOUNT}}, text)["payment.bank_account"].grounded


# ------------------------------------------------------------------------ parties

SELLER = {
    "name": "Hotel Janowiak sp. z o.o.",
    "nip": "4188250302",
    "address_line1": "al. Główna 406",
}
BUYER = {"name": "Centrum Szkoleń Wektra", "nip": "5832741092", "address_line1": "ul. Wektorowa 12"}
SEQUENTIAL = (
    "SPRZEDAWCA\nHotel Janowiak sp. z o.o.\nal. Główna 406\n79-104 Skierniewice\n"
    "NIP: 418-825-03-02\nNABYWCA\nCentrum Szkoleń Wektra\nul. Wektorowa 12\n90-361 Łódź\n"
    "NIP: 583-274-10-92\nLp. Nazwa"
)
# OCR of two columns side by side.
COLUMNS = (
    "SPRZEDAWCA NABYWCA\n"
    "Hotel Janowiak sp. z o.o. Centrum Szkoleń Wektra\n"
    "al. Glówna 406 ul. Wektorowa 12\n"
    "79-104 Skierniewice 90-361 Łódź\n"
    "NIP: 418-825-03-02 NIP: 583-274-10-92\n"
    "Lp. Nazwa"
)


def parties(seller: dict[str, str], buyer: dict[str, str], text: str, *, ocr: bool) -> set[str]:
    """The party fields that are grounded."""
    result = ground({"seller": seller, "buyer": buyer}, text, ocr=ocr)
    return {path for path, grounding in result.items() if grounding.grounded}


@pytest.mark.parametrize(("text", "ocr"), [(SEQUENTIAL, False), (COLUMNS, True)])
def test_party_values_in_their_own_section_are_grounded(text: str, ocr: bool) -> None:
    expected = {f"{party}.{field}" for party in ("seller", "buyer") for field in SELLER}
    assert parties(SELLER, BUYER, text, ocr=ocr) == expected


@pytest.mark.parametrize(("text", "ocr"), [(SEQUENTIAL, False), (COLUMNS, True)])
def test_the_other_partys_values_are_contradicted(text: str, ocr: bool) -> None:
    result = ground({"seller": BUYER, "buyer": SELLER}, text, ocr=ocr)
    for path, grounding in result.items():
        assert not grounding.grounded and grounding.contradicted, path


def test_stacked_headers_do_not_constrain_the_parties() -> None:
    # One OCR reading: both headers first, then both blocks; which block is whose cannot
    # be told from the text, so the values are grounded as before the fix.
    text = SEQUENTIAL.replace("SPRZEDAWCA\n", "SPRZEDAWCA\n\nNABYWCA\n\n").replace(
        "NABYWCA\nCentrum", "Centrum"
    )
    assert text.count("NABYWCA") == 1
    assert len(parties(SELLER, BUYER, text, ocr=True)) == 6


def test_a_value_alone_on_its_line_is_in_either_column() -> None:
    # The seller has one address line fewer: the buyer's line starts its line.
    text = COLUMNS.replace("79-104 Skierniewice 90-361 Łódź", "79-104 Skierniewice\n90-361 Łódź")
    seller = {**SELLER, "address_line2": "79-104 Skierniewice"}
    buyer = {**BUYER, "address_line2": "90-361 Łódź"}
    grounded = parties(seller, buyer, text, ocr=True)
    assert {"seller.address_line2", "buyer.address_line2"} <= grounded


def test_a_misread_header_still_tells_the_left_column() -> None:
    text = COLUMNS.replace("SPRZEDAWCA NABYWCA", "SPRZEDAWCA NABYNSA")
    assert "seller.nip" in parties(SELLER, BUYER, text, ocr=True)
    assert "seller.nip" not in parties({**SELLER, "nip": BUYER["nip"]}, BUYER, text, ocr=True)


def test_country_from_polska_only_in_the_partys_section() -> None:
    text = "Sprzedawca: Alpha GmbH\nHauptstraße 1\n10115 Berlin\nPolska\nNabywca: Beta"
    seller = {"name": "Alpha GmbH", "address_line2": "10115 Berlin", "country_code": "PL"}
    buyer = {"name": "Beta", "country_code": "PL"}
    result = ground({"seller": seller, "buyer": buyer}, text)
    assert result["seller.country_code"].grounded
    assert not result["buyer.country_code"].grounded


def test_country_pl_from_another_partys_postal_code_is_not_grounded() -> None:
    # Probe 1: a German address and "Polska" somewhere without party sections.
    data = {
        "buyer": {"address_line2": "90-361 Łódź", "country_code": "PL"},
        "seller": {"address_line2": "10115 Berlin", "country_code": "PL"},
    }
    result = ground(data, "90-361 Łódź\n10115 Berlin, Polska? no")
    assert result["buyer.country_code"].grounded
    assert not result["seller.country_code"].grounded


# --------------------------------------------------------- probe 6: whole invoices

TEXT = f"""Faktura VAT nr FV/7/2026
Data wystawienia: 12.03.2026  Data sprzedaży: 10.03.2026
Sprzedawca: Alfa Szkolenia sp. z o.o.  NIP 526-025-02-74
ul. Długa 5, 90-361 Łódź
Nabywca: Centrum Kształcenia  NIP {ORGANIZATION_NIP}
ul. Krótka 1, 00-001 Warszawa
Lp. Nazwa J.m. Ilość Cena netto Wartość netto VAT
1 Podręcznik BHP szt. 2 150,00 300,00 23%
2 Szkolenie wstępne usł. 3 250,00 750,00 23%
Razem netto 1 050,00 VAT 241,50 brutto 1 291,50 zł
W tym 23% 1 050,00 241,50
Termin płatności: 26.03.2026  Forma płatności: przelew
Konto: 61 1090 1014 0000 0712 1981 2874
"""
LINES = [
    {
        "position": 1,
        "name": "Podręcznik BHP",
        "unit": "szt.",
        "quantity": "2",
        "unit_net_price": "150.00",
        "net_value": "300.00",
        "vat_rate": "23",
    },
    {
        "position": 2,
        "name": "Szkolenie wstępne",
        "unit": "usł.",
        "quantity": "3",
        "unit_net_price": "250.00",
        "net_value": "750.00",
        "vat_rate": "23",
    },
]


def invoice(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "number": "FV/7/2026",
        "issue_date": "2026-03-12",
        "sale_date": "2026-03-10",
        "place_of_issue": None,
        "currency": "PLN",
        "seller": {
            "name": "Alfa Szkolenia sp. z o.o.",
            "nip": "5260250274",
            "address_line1": "ul. Długa 5",
            "address_line2": "90-361 Łódź",
            "country_code": "PL",
        },
        "buyer": {
            "name": "Centrum Kształcenia",
            "nip": ORGANIZATION_NIP,
            "address_line1": "ul. Krótka 1",
            "address_line2": "00-001 Warszawa",
            "country_code": "PL",
        },
        "lines": copy.deepcopy(LINES),
        "rate_totals": [{"rate": "23", "net": "1050.00", "vat": "241.50"}],
        "total_net": "1050.00",
        "total_vat": "241.50",
        "total_gross": "1291.50",
        "payment": {
            "due_date": "2026-03-26",
            "form": "6",
            "bank_account": "61109010140000071219812874",
            "paid": False,
            "payment_date": None,
        },
        "exemption_basis": None,
    }
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(data.get(key), dict):
            data[key] = {**data[key], **value}
        else:
            data[key] = value
    return data


def review(data: dict[str, Any], text: str = TEXT) -> dict[str, FieldState]:
    """Rule and field-state findings as the validate stage makes them: failed rules and
    not-confirmed fields (empty: the document would be APPROVED)."""
    parsed = Invoice.model_validate(data)
    extracted = parsed.model_dump(mode="json")
    rules = rule_findings(parsed, reference_date=date(2026, 3, 20), duplicates=[])
    groundings = ground_fields(extracted, text, ocr=False)
    fields = field_state_findings(extracted, rules, from_xml=False, groundings=groundings)
    problems = {f"rule {f.code}": FieldState.RULE_FAILED for f in rules if not f.passed}
    problems |= {f.field or "": f.field_state for f in fields if not f.passed and f.field_state}
    return problems


def test_the_correct_reading_is_approved() -> None:
    assert review(invoice()) == {}


def test_names_swapped_between_rows_go_to_review() -> None:
    swapped = copy.deepcopy(LINES)
    swapped[0]["name"], swapped[1]["name"] = swapped[1]["name"], swapped[0]["name"]
    swapped[0]["unit"], swapped[1]["unit"] = swapped[1]["unit"], swapped[0]["unit"]
    problems = review(invoice(lines=swapped))
    assert {"lines[0].unit_net_price", "lines[0].net_value", "lines[0].quantity"} <= set(problems)
    assert problems["lines[0].quantity"] is FieldState.UNCERTAIN


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"sale_date": "2026-03-12"}, "sale_date"),  # := the issue date
        ({"payment": {"due_date": "2026-03-10"}}, "payment.due_date"),  # := the sale date
    ],
)
def test_a_date_from_another_label_goes_to_review(changes: dict[str, Any], field: str) -> None:
    assert field in review(invoice(**changes))


def test_paid_on_an_unpaid_invoice_printing_zaplacono_zero_goes_to_review() -> None:
    text = TEXT + "Zapłacono: 0,00 zł  Do zapłaty: 1 291,50 zł\n"
    data = invoice(payment={"paid": True, "payment_date": "2026-03-12"})
    assert "payment.paid" in review(data, text)
    assert review(invoice(), text) == {}


def test_a_paid_invoice_is_approved() -> None:
    text = TEXT.replace("Termin płatności: 26.03.2026", "Zapłacono: 12.03.2026") + (
        "Do zapłaty: 0,00 zł\n"
    )
    data = invoice(payment={"paid": True, "payment_date": "2026-03-12", "due_date": None})
    assert review(data, text) == {}
    unpaid = invoice(payment={"due_date": None})
    assert "payment.paid" in review(unpaid, text)


ZW_TEXT = (
    TEXT.replace("23%", "zw")
    .replace(
        "Razem netto 1 050,00 VAT 241,50 brutto 1 291,50 zł",
        "Razem netto 1 050,00 VAT 0,00 brutto 1 050,00 zł",
    )
    .replace("W tym zw 1 050,00 241,50", "W tym zw 1 050,00 0,00")
    + "Podstawa zwolnienia: art. 43 ust. 1 pkt 29 lit. b ustawy o VAT\n"
)


def zero_rated(rate: str, *, basis: str | None) -> dict[str, Any]:
    return invoice(
        lines=[{**line, "vat_rate": rate} for line in LINES],
        rate_totals=[{"rate": rate, "net": "1050.00", "vat": "0.00"}],
        total_vat="0.00",
        total_gross="1050.00",
        exemption_basis=basis,
    )


def test_an_exempt_invoice_read_as_zero_rated_goes_to_review() -> None:
    problems = review(zero_rated("0 KR", basis=None), ZW_TEXT)
    assert {"lines[0].vat_rate", "lines[1].vat_rate", "rate_totals[0].rate"} <= set(problems)
    assert set(problems.values()) == {FieldState.UNCERTAIN}


def test_the_exempt_reading_is_approved() -> None:
    basis = "art. 43 ust. 1 pkt 29 lit. b ustawy o VAT"
    assert review(zero_rated("zw", basis=basis), ZW_TEXT) == {}


def test_a_zero_rated_invoice_printing_its_rate_is_approved() -> None:
    text = ZW_TEXT.replace(" zw", " 0%").replace(
        "Podstawa zwolnienia: art. 43 ust. 1 pkt 29 lit. b ustawy o VAT\n", ""
    )
    assert review(zero_rated("0 KR", basis=None), text) == {}
