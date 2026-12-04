"""`review.bank_history.seller_name_key`: when two seller names are the same supplier."""

import pytest

from digital_mailroom.review.bank_history import seller_name_key


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("Hurtownia Kowalski Sp. z o.o.", "HURTOWNIA KOWALSKI SP. Z O.O."),
        ("Hurtownia Kowalski Sp. z o.o.", "Hurtownia  Kowalski  sp. z o. o."),
        (
            "Hurtownia Kowalski Sp. z o.o.",
            "Hurtownia Kowalski spółka z ograniczoną odpowiedzialnością",
        ),
        ("Hurtownia Kowalski Sp. z o.o.", "Hurtownia Kowalski sp.zoo"),
        ("Łódzkie Zakłady S.A.", "LODZKIE ZAKLADY spółka akcyjna"),
        ("Biuro Rachunkowe Nowak s.c.", "Biuro Rachunkowe Nowak spółka cywilna"),
        ("Nowak i Wspólnicy Sp.j.", "Nowak i Wspolnicy spółka jawna"),
        ("Alfa Sp. k.", "ALFA spółka komandytowa"),
        ("Beta S.K.A.", "Beta spółka komandytowo-akcyjna"),
        ("Gamma P.S.A.", "Gamma prosta spółka akcyjna"),
        ('"Delta" - Usługi', "DELTA USŁUGI"),
    ],
)
def test_spellings_of_one_supplier_have_one_key(left: str, right: str) -> None:
    assert seller_name_key(left) == seller_name_key(right)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("Hurtownia Kowalski Sp. z o.o.", "Hurtownia Nowak Sp. z o.o."),
        ("Alfa S.A.", "Alfa Sp. z o.o."),
        ("Alfa Sp. k.", "Alfa S.K.A."),
        ("Kowalski", "Kowalska"),
    ],
)
def test_other_suppliers_have_other_keys(left: str, right: str) -> None:
    assert seller_name_key(left) != seller_name_key(right)


def test_a_name_of_punctuation_only_has_an_empty_key() -> None:
    assert seller_name_key(" -- . ") == ""
