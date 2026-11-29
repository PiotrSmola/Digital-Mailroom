"""Regression tests for the second stage-3 grounding review: wrong readings that were
still approved, and right ones that could never be.

Every case starts from one generated invoice (the PDF text layer of seed 20261101,
record 0, as the `text` stage stores it) plus a small text edit, like the reviewer's
probes (`p_accounts`, `p_dates`, `p2`-`p5`). A wrong reading must go to review; a right
one must be approved.
"""

import copy
import random
import time
from typing import Any

import pytest

from digital_mailroom.domain.document import FieldState
from digital_mailroom.domain.rules.bank_account import format_nrb, generate_nrb
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.extraction.grounding import ground_fields
from digital_mailroom.pipeline.stages.validate import field_state_findings, rule_findings
from digital_mailroom.tools.synth.records import REFERENCE_DATE

EXPECTED: dict[str, Any] = {
    "number": "013/09/26",
    "issue_date": "2026-09-27",
    "sale_date": "2026-09-27",
    "place_of_issue": "Żywiec",
    "currency": "PLN",
    "seller": {
        "name": "Ubezpieczenia Budzyń S.A.",
        "nip": "3779358054",
        "address_line1": "plac Niepodległości 21",
        "address_line2": "17-340 Żywiec",
        "country_code": "PL",
    },
    "buyer": {
        "name": "Centrum Szkoleń Zawodowych Wektra",
        "nip": "5832741092",
        "address_line1": "ul. Wektorowa 12",
        "address_line2": "90-361 Łódź",
        "country_code": "PL",
    },
    "lines": [
        {
            "position": 1,
            "name": "Ubezpieczenie sprzętu elektronicznego \u2013 polisa roczna",
            "unit": "usł.",
            "quantity": "1",
            "unit_net_price": "2060.00",
            "net_value": "2060.00",
            "vat_rate": "zw",
        },
        {
            "position": 2,
            "name": "Ubezpieczenie NNW uczestników kursu",
            "unit": "os.",
            "quantity": "50",
            "unit_net_price": "19.00",
            "net_value": "950.00",
            "vat_rate": "zw",
        },
        {
            "position": 3,
            "name": "Ubezpieczenie OC działalności \u2013 rata kwartalna",
            "unit": "usł.",
            "quantity": "1",
            "unit_net_price": "1000.00",
            "net_value": "1000.00",
            "vat_rate": "zw",
        },
    ],
    "rate_totals": [{"rate": "zw", "net": "4010.00", "vat": "0.00"}],
    "total_net": "4010.00",
    "total_vat": "0.00",
    "total_gross": "4010.00",
    "payment": {
        "due_date": "2026-10-07",
        "form": "6",
        "bank_account": "65098128657135216173113632",
        "paid": False,
        "payment_date": None,
    },
    "exemption_basis": "art. 43 ust. 1 pkt 37 ustawy o VAT",
}
DATES = "Data wystawienia: 27.09.2026\nData sprzedaży: 27.09.2026\n"
SELLER = (
    "SPRZEDAWCA\nUbezpieczenia Budzyń S.A.\nplac Niepodległości 21\n17-340 Żywiec\n"
    "NIP: 377-935-80-54\n"
)
BUYER = (
    "NABYWCA\nCentrum Szkoleń Zawodowych Wektra\nul. Wektorowa 12\n90-361 Łódź\n"
    "NIP: 583-274-10-92\n"
)
ROW_1 = (
    "1 Ubezpieczenie sprzętu elektronicznego \u2013 polisa\nroczna\nusł. 1 2 060,00 2 060,00 zw\n"
)
ACCOUNT = "Numer rachunku: 65 0981 2865 7135 2161 7311 3632\n"
DUE = "Termin płatności: 07.10.2026\n"
TOTAL_DUE = "Razem do zapłaty: 4 010,00 PLN\n"
TEXT = (
    "Faktura VAT\nnr 013/09/26\nMiejsce wystawienia: Żywiec\n"
    + DATES
    + SELLER
    + BUYER
    + "Lp. Nazwa towaru/usługi J.m. Ilość Cena jedn.\nnetto Wartość netto Stawka\nVAT\n"
    + ROW_1
    + "2 Ubezpieczenie NNW uczestników kursu os. 50 19,00 950,00 zw\n"
    "3 Ubezpieczenie OC działalności \u2013 rata kwartalna usł. 1 1 000,00 1 000,00 zw\n"
    "Forma płatności: przelew\n"
    + DUE
    + ACCOUNT
    + "Podstawa zwolnienia z VAT (zw): art. 43 ust. 1 pkt 37\nustawy o VAT\n"
    "Stawka VAT Netto VAT Brutto\nzw 4 010,00 0,00 4 010,00\nRazem 4 010,00 0,00 4 010,00\n"
    + TOTAL_DUE
    + "Słownie: cztery tysiące dziesięć złotych 00/100\n"
    "Osoba upoważniona do odbioru Osoba upoważniona do wystawienia\n"
    "Dokument wygenerowany na potrzeby demonstracji systemu Digital Mailroom"
)


def edited(*replacements: tuple[str, str]) -> str:
    text = TEXT
    for old, new in replacements:
        assert old in text, old
        text = text.replace(old, new)
    return text


def data(**changes: Any) -> dict[str, Any]:
    result = copy.deepcopy(EXPECTED)
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = {**result[key], **value}
        else:
            result[key] = value
    return result


def review(extracted: dict[str, Any], text: str = TEXT) -> dict[str, FieldState]:
    """Failed rules and not-confirmed fields (empty: the validate stage approves)."""
    invoice = Invoice.model_validate(extracted)
    dumped = invoice.model_dump(mode="json")
    rules = rule_findings(invoice, reference_date=REFERENCE_DATE, duplicates=[])
    groundings = ground_fields(dumped, text, ocr=False)
    fields = field_state_findings(dumped, rules, from_xml=False, groundings=groundings)
    problems = {f"rule {f.code}": FieldState.RULE_FAILED for f in rules if not f.passed}
    problems |= {f.field or "": f.field_state for f in fields if not f.passed and f.field_state}
    return problems


def test_the_base_document_is_approved() -> None:
    assert review(data()) == {}


# ------------------------------------------------------------------- seller NIP


@pytest.mark.parametrize("header", ["NABYWCA", "KLIENT", "ZAMAWIAJĄCY", "Nabywoa"])
def test_the_buyers_nip_as_the_sellers_goes_to_review(header: str) -> None:
    # An unknown (or misread) buyer header gave the parties no sections: the rule
    # catches the swap whatever the layout.
    text = edited((BUYER, BUYER.replace("NABYWCA", header)))
    problems = review(data(seller={"nip": EXPECTED["buyer"]["nip"]}), text)
    assert "rule seller_not_buyer" in problems
    assert problems["seller.nip"] is FieldState.RULE_FAILED


# ---------------------------------------------------------------------- parties


def swapped_parties() -> dict[str, Any]:
    extracted = data()
    for key in ("name", "address_line1", "address_line2"):
        extracted["seller"][key] = EXPECTED["buyer"][key]
        extracted["buyer"][key] = EXPECTED["seller"][key]
    return extracted


@pytest.mark.parametrize(
    "text",
    [
        edited((BUYER, BUYER.replace("NABYWCA", "KLIENT"))),
        edited((SELLER, SELLER.replace("SPRZEDAWCA", "DOSTAWCA"))),
        edited((BUYER, BUYER.replace("NABYWCA", "Nabywoa"))),  # only the seller has a section
    ],
    ids=["klient", "dostawca", "misread-buyer-header"],
)
def test_swapped_parties_go_to_review(text: str) -> None:
    problems = review(swapped_parties(), text)
    assert {"seller.name", "buyer.name", "seller.address_line1"} <= set(problems)


@pytest.mark.parametrize("header", ["KLIENT", "ZAMAWIAJĄCY", "USŁUGOBIORCA"])
def test_buyer_name_from_the_seller_goes_to_review(header: str) -> None:
    text = edited((BUYER, BUYER.replace("NABYWCA", header)))
    assert "buyer.name" in review(data(buyer={"name": EXPECTED["seller"]["name"]}), text)
    assert review(data(), text) == {}


def test_a_section_ends_at_its_nip_line() -> None:
    # The buyer block follows the seller's NIP line without a known header: the seller's
    # section stops at its NIP, so the buyer's lines are not the seller's.
    text = edited((BUYER, BUYER.replace("NABYWCA\n", "")))
    assert "seller.address_line1" in review(
        data(seller={"address_line1": EXPECTED["buyer"]["address_line1"]}), text
    )


def test_the_recipient_is_not_the_buyer() -> None:
    text = edited(
        (BUYER, BUYER + "ODBIORCA\nSzkoła Policealna Wektra\nul. Bajkowa 3\n90-001 Łódź\n")
    )
    assert "buyer.name" in review(data(buyer={"name": "Szkoła Policealna Wektra"}), text)


def test_side_by_side_columns_are_approved() -> None:
    side = (
        "Sprzedawca: Nabywca:\n"
        "Ubezpieczenia Budzyń S.A. Centrum Szkoleń Zawodowych Wektra\n"
        "plac Niepodległości 21 ul. Wektorowa 12\n"
        "17-340 Żywiec 90-361 Łódź\n"
        "NIP: 377-935-80-54 NIP: 583-274-10-92\n"
    )
    assert review(data(), edited((SELLER + BUYER, side))) == {}


# ------------------------------------------------------------- invoice number


def test_another_documents_number_goes_to_review() -> None:
    text = edited(("nr 013/09/26\n", "nr 013/09/26\nNr zamówienia: ZAM/552/2026\n"))
    assert "number" in review(data(number="ZAM/552/2026"), text)
    assert review(data(), text) == {}


@pytest.mark.parametrize("label", ["Numer KSeF:", "WZ nr", "Umowa nr", "Zlecenie:"])
def test_a_number_after_a_foreign_label_is_not_grounded(label: str) -> None:
    text = edited(("nr 013/09/26\n", f"nr 013/09/26\n{label} 77/2026\n"))
    assert "number" in review(data(number="77/2026"), text)


@pytest.mark.parametrize("reference", ["WZ nr 123", "Referencja 552/2026"])
def test_an_unrelated_number_near_the_invoice_title_goes_to_review(reference: str) -> None:
    text = edited(("nr 013/09/26\n", f"nr 013/09/26\n{reference}\n"))
    wrong = reference.rsplit(maxsplit=1)[-1]
    assert "number" in review(data(number=wrong), text)
    assert review(data(), text) == {}


def test_a_short_invoice_number_is_grounded_under_its_own_label() -> None:
    text = edited(("nr 013/09/26\n", "nr 123\nWZ nr 124\n"))
    assert review(data(number="123"), text) == {}


# ------------------------------------------------------------------------ dates


@pytest.mark.parametrize(
    "dates",
    [
        "Data wystawienia: 27.09.2026\nData dokonania dostawy: 27.09.2026\n",
        "Data wystawienia: 27.09.2026\n"
        "Data dokonania lub zakończenia dostawy towarów lub wykonania usługi: 27.09.2026\n",
        "Data wystawienia: 27.09.2026\nData wykonania usługi: 27.09.2026\n",
        "Data wystawienia: 27.09.2026\nData sprzedaży (wykonania usługi): 27.09.2026\n",
        "Data wystawienia: 27.09.2026 Miejsce wystawienia: Żywiec\nData sprzedaży: 27.09.2026\n",
        "Data wystawienia i sprzedaży: 27.09.2026\n",
        "Data sprzedaży i wystawienia: 27.09.2026\n",
        "Żywiec, 27.09.2026\nData sprzedaży: 27.09.2026\n",
    ],
)
def test_right_date_layouts_are_approved(dates: str) -> None:
    assert review(data(), edited((DATES, dates))) == {}


@pytest.mark.parametrize(
    "due",
    [
        "Termin płatności: 10 dni, tj. do dnia 07.10.2026\n",
        "Forma płatności Termin płatności Kwota\nprzelew 07.10.2026 4 010,00\n",
    ],
)
def test_right_due_date_layouts_are_approved(due: str) -> None:
    assert review(data(), edited((DUE, due))) == {}


@pytest.mark.parametrize(
    ("dates", "changes", "field"),
    [
        (
            "Data wystawienia: 27.09.2026\n"
            "Data sprzedaży: 27.09.2026 Data zamówienia: 20.09.2026\n",
            {"sale_date": "2026-09-20"},
            "sale_date",
        ),
        (
            "Data wystawienia: 27.09.2026 Data zamówienia: 20.09.2026\n"
            "Data sprzedaży: 27.09.2026\n",
            {"issue_date": "2026-09-20"},
            "issue_date",
        ),
        (
            "Data wystawienia: 27.09.2026\nData sprzedaży: 27.09.2026 Termin: 07.10.2026\n",
            {"sale_date": "2026-10-07"},
            "sale_date",
        ),
    ],
)
def test_a_date_from_an_unknown_label_goes_to_review(
    dates: str, changes: dict[str, Any], field: str
) -> None:
    assert field in review(data(**changes), edited((DATES, dates)))


def test_an_unlabelled_issue_date_is_not_the_date_after_termin() -> None:
    text = edited(
        (DATES, "Żywiec, 27.09.2026\nData sprzedaży: 27.09.2026\n"), (DUE, "Termin: 07.10.2026\n")
    )
    assert "issue_date" in review(data(issue_date="2026-10-07"), text)


def test_a_service_period_in_a_line_name_is_not_the_due_date() -> None:
    period = "rata kwartalna 01.10.2026-31.12.2026"
    text = edited((DUE, "Płatne w terminie 10 dni\n"), ("rata kwartalna", period))
    lines = copy.deepcopy(EXPECTED["lines"])
    lines[2]["name"] = f"Ubezpieczenie OC działalności \u2013 {period}"
    extracted = data(lines=lines, payment={"due_date": "2026-10-01"})
    assert "payment.due_date" in review(extracted, text)


def test_the_place_of_issue_is_not_the_buyers_city() -> None:
    assert "place_of_issue" in review(data(place_of_issue="Łódź"))
    text = edited(("Miejsce wystawienia: Żywiec\n", ""))
    assert "place_of_issue" in review(data(place_of_issue="Łódź"), text)
    # Without its label, the seller's city in the seller's block is no place of issue.
    assert "place_of_issue" in review(data(), text)


# ------------------------------------------------------------------------- paid


def paid_text(tail: str, form: str = "gotówka") -> str:
    return edited((TOTAL_DUE, tail), ("Forma płatności: przelew", f"Forma płatności: {form}"))


@pytest.mark.parametrize(
    "tail",
    [
        TOTAL_DUE + "Zapłacono: 4 010,00 PLN\nPozostało do zapłaty: 0,00 PLN\n",
        TOTAL_DUE + "Zapłacono gotówką: 4 010,00 PLN\n",
        "Razem: 4 010,00 PLN\nZapłacono: 4 010,00 PLN\n",
        "Razem brutto: 4 010,00 PLN\nZapłacono: 4 010,00 PLN\nDo zapłaty: 0,00 PLN\n",
    ],
)
def test_the_standard_paid_layouts_confirm_paid(tail: str) -> None:
    extracted = data(payment={"form": "1", "paid": True, "payment_date": "2026-09-27"})
    problems = review(extracted, paid_text(tail))
    assert "payment.paid" not in problems
    assert "payment.paid" in review(data(payment={"form": "1"}), paid_text(tail))


def test_a_remaining_amount_is_against_paid() -> None:
    tail = TOTAL_DUE + "Zapłacono: 1 000,00 PLN\nPozostało do zapłaty: 3 010,00 PLN\n"
    extracted = data(payment={"paid": True, "payment_date": "2026-09-27"})
    assert "payment.paid" in review(extracted, paid_text(tail, "przelew"))


def card_text() -> str:
    return edited(("Forma płatności: przelew", "Forma płatności: karta"), (DUE, ""), (ACCOUNT, ""))


def card_payment(**changes: Any) -> dict[str, Any]:
    return {"form": "2", "bank_account": None, "due_date": None, **changes}


def test_a_card_invoice_read_as_unpaid_goes_to_review() -> None:
    # "Razem do zapłaty" on a till receipt-like invoice is the amount paid by card.
    assert "payment.paid" in review(data(payment=card_payment()), card_text())


def test_a_card_invoice_with_its_payment_date_is_approved_as_paid() -> None:
    text = edited(
        ("Forma płatności: przelew", "Forma płatności: karta"),
        (DUE, ""),
        (ACCOUNT, ""),
        (DATES, DATES.replace("Data sprzedaży", "Data zapłaty: 27.09.2026\nData sprzedaży")),
    )
    extracted = data(payment=card_payment(paid=True, payment_date="2026-09-27"))
    assert review(extracted, text) == {}


# --------------------------------------------------------------------- accounts

OTHER = generate_nrb(random.Random(7))
MAIN = EXPECTED["payment"]["bank_account"]
MAIN_SHOWN, OTHER_SHOWN = format_nrb(MAIN), format_nrb(OTHER)


def with_account(account: str) -> dict[str, Any]:
    return data(payment={"bank_account": account})


def test_the_buyers_labelled_account_goes_to_review() -> None:
    text = edited((BUYER, BUYER + f"Nr konta: {OTHER_SHOWN}\n"))
    assert "payment.bank_account" in review(with_account(OTHER), text)
    assert review(data(), text) == {}


def test_a_foreign_currency_account_goes_to_review() -> None:
    text = edited(
        (ACCOUNT, f"Numer rachunku (PLN): {MAIN_SHOWN}\nNumer rachunku (EUR): {OTHER_SHOWN}\n")
    )
    assert "payment.bank_account" in review(with_account(OTHER), text)
    # The PLN account is confirmed (the currency is uncertain: "EUR" is printed).
    assert set(review(data(), text)) == {"currency"}


def test_the_buyers_account_does_not_move_up_past_a_misread_one() -> None:
    misread = MAIN_SHOWN[:-1] + ("0" if MAIN_SHOWN[-1] != "0" else "1")
    text = edited(
        (ACCOUNT, f"Numer rachunku: {misread}\n"), (BUYER, BUYER + f"Nr konta: {OTHER_SHOWN}\n")
    )
    assert "payment.bank_account" in review(with_account(OTHER), text)


def test_an_account_without_a_label_among_several_goes_to_review() -> None:
    text = edited((ACCOUNT, f"{MAIN_SHOWN}\nRef. {OTHER_SHOWN}\n"))
    assert "payment.bank_account" in review(with_account(OTHER), text)
    assert "payment.bank_account" in review(data(), text)


def test_an_unlabelled_vat_account_cannot_replace_the_payment_account() -> None:
    accounts = f"{MAIN_SHOWN}\n{OTHER_SHOWN} (VAT)\n"
    text = edited((ACCOUNT, accounts))
    assert "payment.bank_account" in review(with_account(OTHER), text)
    assert review(data(), text) == {}


@pytest.mark.parametrize(
    "accounts",
    [
        f"Rachunek: {MAIN_SHOWN}\nRachunek VAT: {OTHER_SHOWN}",
        f"Rachunek do wpłat: {MAIN_SHOWN}\nRachunek VAT: {OTHER_SHOWN}",
        f"Nr konta bankowego: {MAIN_SHOWN}\nRachunek VAT: {OTHER_SHOWN}",
        f"IBAN: PL{MAIN}\nRachunek VAT: {OTHER_SHOWN}",
        f"IBAN: PL {MAIN_SHOWN}\nKonto VAT: {OTHER_SHOWN}",
        f"Nr rach.: {MAIN_SHOWN}\nNr rach. VAT: {OTHER_SHOWN}",
        "Numer rachunku: Powszechna Kasa Oszczędności Bank Polski S.A. Oddział 1 w "
        f"Warszawie\n{MAIN_SHOWN}\nRachunek VAT: {OTHER_SHOWN}",
        f"Bank Numer rachunku SWIFT\nmBank S.A. {MAIN_SHOWN} BREXPLPW\nRachunek VAT: {OTHER_SHOWN}",
        f"Konto VAT: {OTHER_SHOWN}\nNumer rachunku: {MAIN_SHOWN}",
        f"Wpłaty prosimy kierować na rachunek: {MAIN_SHOWN}\nRachunek VAT: {OTHER_SHOWN}",
        f"Przelew na konto {MAIN_SHOWN}\nRachunek VAT {OTHER_SHOWN}",
        f"Rachunek bankowy: {MAIN_SHOWN}\nRachunek VAT: {OTHER_SHOWN}",
        f"Nr rachunku PLN: {MAIN_SHOWN} Nr rachunku VAT: {OTHER_SHOWN}",
        f"Numer rachunku: {OTHER_SHOWN} (VAT) {MAIN_SHOWN}",
    ],
)
def test_right_account_layouts_are_approved(accounts: str) -> None:
    assert review(data(), edited((ACCOUNT, accounts + "\n"))) == {}


# ------------------------------------------------------------------------- rows


def prefix_rows() -> tuple[dict[str, Any], str]:
    lines = copy.deepcopy(EXPECTED["lines"])
    lines[0]["name"] = "Ubezpieczenie NNW"
    return data(lines=lines), edited((ROW_1, "1 Ubezpieczenie NNW usł. 1 2 060,00 2 060,00 zw\n"))


def test_a_name_that_prefixes_another_lines_name_keeps_its_own_row() -> None:
    extracted, text = prefix_rows()
    assert review(extracted, text) == {}
    extracted["lines"][0]["unit"] = "os."  # line 1's unit
    assert "lines[0].unit" in review(extracted, text)


def test_zero_rated_reading_of_an_exempt_invoice_goes_to_review() -> None:
    lines = [dict(line, vat_rate="0 KR") for line in EXPECTED["lines"]]
    extracted = data(lines=lines, rate_totals=[{"rate": "0 KR", "net": "4010.00", "vat": "0.00"}])
    extracted["exemption_basis"] = None
    text = edited(("os. 50 19,00 950,00 zw", "os. 50 19,00 950,00 zw rabat 0%"))
    problems = review(extracted, text)
    assert {"rate_totals[0].rate", "lines[0].vat_rate"} <= set(problems)


# ------------------------------------------------------------------ performance


def test_many_lines_ground_in_linear_time() -> None:
    """Row windows used to search every sibling row per value (800 lines: 8-10 s)."""
    extracted = data()
    rows: list[str] = []
    extracted["lines"] = []
    for index in range(400):
        name = f"Pozycja towarowa numer {index:04d}"
        extracted["lines"].append(
            {
                "position": index + 1,
                "name": name,
                "unit": "szt.",
                "quantity": "2",
                "unit_net_price": "10.00",
                "net_value": "20.00",
                "vat_rate": "23",
            }
        )
        rows.append(f"{index + 1} {name} szt. 2 10,00 20,00 23%")
    # Measure algorithm cost independently of competing Docker services.
    for ocr in (False, True):
        start = time.process_time()
        result = ground_fields(extracted, "\n".join(rows), ocr=ocr)
        assert time.process_time() - start < 4.0
        assert result["lines[399].net_value"].grounded
