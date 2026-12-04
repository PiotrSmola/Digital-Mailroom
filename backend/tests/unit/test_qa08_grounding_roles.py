"""QA of grounding by role (`extraction.grounding`): a value printed in the wrong place is not
confirmed, the right one is, on invoices of the project's synth generator (their PDF text
layer) and on hand-written text. Written from the acceptance criteria, not from the code.

"Confirmed" is `Grounding.grounded`; a value printed somewhere else than its role puts it
is also never `grounded`.
"""

import copy
import json
import os
import subprocess
import sys
from collections.abc import Callable
from typing import Any

import pytest

from digital_mailroom.extraction import pdf_layer
from digital_mailroom.extraction.grounding import Grounding, ground_fields
from digital_mailroom.tools.synth.records import InvoiceRecord, generate_invoice_records
from digital_mailroom.tools.synth.render_pdf import PDF_LAYOUTS, render_invoice_pdf


def grounded(extracted: dict[str, Any], text: str, *, ocr: bool = False) -> dict[str, bool]:
    return {path: g.grounded for path, g in ground_fields(extracted, text, ocr=ocr).items()}


# ------------------------------------------------------------------ hand-written text

SELLER_BLOCK = (
    "Ubezpieczenia Budzyń S.A.\nplac Niepodległości 21\n17-340 Żywiec\nNIP: 377-935-80-54\n"
)
BUYER_BLOCK = (
    "Centrum Szkoleń Zawodowych Wektra\nul. Wektorowa 12\n90-361 Łódź\nNIP: 583-274-10-92\n"
)
SELLER = {
    "name": "Ubezpieczenia Budzyń S.A.",
    "nip": "3779358054",
    "address_line1": "plac Niepodległości 21",
    "address_line2": "17-340 Żywiec",
}
BUYER = {
    "name": "Centrum Szkoleń Zawodowych Wektra",
    "nip": "5832741092",
    "address_line1": "ul. Wektorowa 12",
    "address_line2": "90-361 Łódź",
}
# Names and addresses swapped, the NIPs left where they are (a model that swapped the NIPs
# too reads the text consistently wrong, and only the headers could tell).
SWAPPED = {
    "seller": {**BUYER, "nip": SELLER["nip"]},
    "buyer": {**SELLER, "nip": BUYER["nip"]},
}
SWAPPED_FIELDS = ("name", "nip", "address_line1", "address_line2")
CORRECT = {"seller": {**SELLER}, "buyer": {**BUYER}}
TAIL = (
    "Lp. Nazwa J.m. Ilość Cena netto Wartość netto Stawka\n"
    "1 Usługa szkoleniowa usł. 3 100,00 300,00 23\n"
    "Razem do zapłaty: 369,00 PLN\n"
)


def columns(left: str, right: str, gap: int = 6) -> str:
    """Two blocks side by side, line by line (as a two-column page reads)."""
    rows_left, rows_right = left.splitlines(), right.splitlines()
    width = max(map(len, rows_left)) + gap
    return (
        "\n".join(f"{a.ljust(width)}{b}" for a, b in zip(rows_left, rows_right, strict=True)) + "\n"
    )


PARTY_LAYOUTS: dict[str, str] = {
    "headers-on-one-line-then-blocks": ("Sprzedawca Nabywca\n" + SELLER_BLOCK + BUYER_BLOCK),
    "headers-on-one-line-then-columns": (
        "Sprzedawca        Nabywca\n" + columns(SELLER_BLOCK, BUYER_BLOCK)
    ),
    "stacked-headers-then-blocks": "Sprzedawca\nNabywca\n" + SELLER_BLOCK + BUYER_BLOCK,
    "headers-above-their-blocks": ("Sprzedawca\n" + SELLER_BLOCK + "Nabywca\n" + BUYER_BLOCK),
    "no-headers": SELLER_BLOCK + BUYER_BLOCK,
}


def party_text(layout: str) -> str:
    return "Faktura VAT nr 013/09/26\nData wystawienia: 27.09.2026\n" + PARTY_LAYOUTS[layout] + TAIL


@pytest.mark.parametrize("layout", sorted(PARTY_LAYOUTS))
def test_correct_parties_are_confirmed(layout: str) -> None:
    result = grounded(copy.deepcopy(CORRECT), party_text(layout))
    for party in ("seller", "buyer"):
        for field in SWAPPED_FIELDS:
            assert result[f"{party}.{field}"], f"{party}.{field}"


@pytest.mark.parametrize("layout", sorted(PARTY_LAYOUTS))
@pytest.mark.parametrize("field", ["name", "address_line1", "address_line2"])
def test_swapped_parties_are_not_confirmed(layout: str, field: str) -> None:
    result = grounded(copy.deepcopy(SWAPPED), party_text(layout))
    assert not result[f"seller.{field}"], f"seller.{field}"
    assert not result[f"buyer.{field}"], f"buyer.{field}"


@pytest.mark.parametrize("layout", sorted(PARTY_LAYOUTS))
def test_only_the_buyer_taken_from_the_seller_s_block_is_not_confirmed(layout: str) -> None:
    extracted = copy.deepcopy(CORRECT)
    extracted["buyer"] = {**SELLER}
    result = grounded(extracted, party_text(layout))
    assert not result["buyer.name"]
    assert not result["buyer.address_line1"]


# ----------------------------------------------------------------- invoice numbers

NUMBER = "013/09/26"
OTHER = "777/05/26"
OWN_NUMBER_LINES = {
    "numer-faktury": f"Numer faktury: {NUMBER}",
    "nr-dokumentu": f"Nr dokumentu: {NUMBER}",
    "oryginal-newline": f"Faktura VAT oryginał\n{NUMBER}",
    "invoice-no": f"Invoice No. {NUMBER}",
    "invoice-no-colon": f"Invoice No.: {NUMBER}",
    "title": f"Faktura VAT nr {NUMBER}",
    "title-newline": f"Faktura VAT\nnr {NUMBER}",
}
FOREIGN_LINES = {
    "klient": f"Klient nr {OTHER}",
    "proforma": f"Proforma nr {OTHER}",
    "dotyczy": f"Dotyczy faktury nr {OTHER}",
    "zaliczkowa": f"Rozliczenie: Faktura zaliczkowa nr {OTHER}",
    # A lone "Faktura zaliczkowa nr X" line is the invoice's own title (an advance
    # invoice), so it is not a foreign label; only the reference form above is.
    "dotyczy-colon": f"Dotyczy faktury: nr {OTHER}",
}


def number_text(own: str, foreign: str, *, foreign_first: bool = False) -> str:
    head = f"{foreign}\n{own}" if foreign_first else f"{own}\n{foreign}"
    return head + "\nData wystawienia: 27.09.2026\n" + SELLER_BLOCK + BUYER_BLOCK + TAIL


@pytest.mark.parametrize("foreign_first", [False, True])
@pytest.mark.parametrize("foreign", sorted(FOREIGN_LINES))
@pytest.mark.parametrize("own", sorted(OWN_NUMBER_LINES))
def test_the_number_after_another_document_s_label_is_not_confirmed(
    own: str, foreign: str, foreign_first: bool
) -> None:
    text = number_text(OWN_NUMBER_LINES[own], FOREIGN_LINES[foreign], foreign_first=foreign_first)
    assert not grounded({"number": OTHER}, text)["number"]
    assert grounded({"number": NUMBER}, text)["number"]


@pytest.mark.parametrize("foreign", sorted(FOREIGN_LINES))
def test_a_number_printed_only_after_another_document_s_label_is_not_confirmed(
    foreign: str,
) -> None:
    text = FOREIGN_LINES[foreign] + "\n" + SELLER_BLOCK + BUYER_BLOCK + TAIL
    assert not grounded({"number": OTHER}, text)["number"]


@pytest.mark.parametrize("own", sorted(OWN_NUMBER_LINES))
def test_the_number_under_its_own_label_is_confirmed(own: str) -> None:
    text = OWN_NUMBER_LINES[own] + "\n" + SELLER_BLOCK + BUYER_BLOCK + TAIL
    assert grounded({"number": NUMBER}, text)["number"]


# --------------------------------------------------------------------- stacked dates

STACKED = "Data wystawienia\nData sprzedaży\nTermin płatności\n12.03.2026\n11.03.2026\n26.03.2026\n"


def test_stacked_date_labels_pair_with_their_dates_by_position() -> None:
    text = "Faktura VAT nr 1/2026\n" + STACKED + SELLER_BLOCK + BUYER_BLOCK + TAIL
    right = {"issue_date": "2026-03-12", "sale_date": "2026-03-11"}
    assert all(grounded({**right, "payment": {"due_date": "2026-03-26"}}, text).values())


@pytest.mark.parametrize(
    "wrong",
    [
        {"issue_date": "2026-03-11", "sale_date": "2026-03-12"},
        {"issue_date": "2026-03-26"},
        {"sale_date": "2026-03-26"},
        {"sale_date": "2026-03-12"},
        {"issue_date": "2026-03-11"},
        {"payment": {"due_date": "2026-03-12"}},
        {"payment": {"due_date": "2026-03-11"}},
    ],
)
def test_stacked_date_labels_do_not_confirm_a_date_of_another_label(wrong: dict[str, Any]) -> None:
    text = "Faktura VAT nr 1/2026\n" + STACKED + SELLER_BLOCK + BUYER_BLOCK + TAIL
    result = grounded(wrong, text)
    assert not any(result.values()), result


def test_dates_in_a_row_above_their_values_pair_by_position() -> None:
    text = (
        "Faktura VAT nr 1/2026\nData wystawienia   Data sprzedaży   Termin płatności\n"
        "12.03.2026   11.03.2026   26.03.2026\n" + SELLER_BLOCK + BUYER_BLOCK + TAIL
    )
    ok = grounded(
        {
            "issue_date": "2026-03-12",
            "sale_date": "2026-03-11",
            "payment": {"due_date": "2026-03-26"},
        },
        text,
    )
    assert all(ok.values())
    swapped = grounded({"issue_date": "2026-03-11", "sale_date": "2026-03-12"}, text)
    assert not any(swapped.values())


# ------------------------------------------------------------------- "Data płatności"

UNPAID_TRANSFER = (
    "Faktura VAT nr 1/2026\nData wystawienia: 12.03.2026\n"
    + SELLER_BLOCK
    + BUYER_BLOCK
    + TAIL
    + "Forma płatności: przelew\nData płatności: 26.03.2026\n"
    "Numer rachunku: 65 0981 2865 7135 2161 7311 3632\n"
)
PAID_CARD = (
    "Faktura VAT nr 1/2026\nData wystawienia: 12.03.2026\n"
    + SELLER_BLOCK
    + BUYER_BLOCK
    + "Lp. Nazwa J.m. Ilość Cena netto Wartość netto Stawka\n"
    "1 Usługa szkoleniowa usł. 3 100,00 300,00 23\n"
    "Razem brutto: 369,00 PLN\nForma płatności: karta\nData płatności: 26.03.2026\n"
    "Zapłacono: 369,00 PLN\nDo zapłaty: 0,00 PLN\n"
)
TOTALS = {"total_gross": "369.00"}


def test_data_platnosci_confirms_the_due_date_of_an_unpaid_transfer_invoice() -> None:
    extracted = {**TOTALS, "payment": {"form": "6", "paid": False, "due_date": "2026-03-26"}}
    result = grounded(extracted, UNPAID_TRANSFER)
    assert result["payment.due_date"]
    assert result["payment.paid"]


def test_data_platnosci_does_not_confirm_a_payment_date_of_an_unpaid_transfer_invoice() -> None:
    extracted = {**TOTALS, "payment": {"form": "6", "paid": False, "payment_date": "2026-03-26"}}
    assert not grounded(extracted, UNPAID_TRANSFER)["payment.payment_date"]


def test_an_unpaid_transfer_invoice_is_not_paid() -> None:
    extracted = {**TOTALS, "payment": {"form": "6", "paid": True}}
    assert not grounded(extracted, UNPAID_TRANSFER)["payment.paid"]


def test_data_platnosci_confirms_the_payment_date_of_a_paid_card_invoice() -> None:
    extracted = {
        **TOTALS,
        "payment": {"form": "1", "paid": True, "payment_date": "2026-03-26"},
    }
    result = grounded(extracted, PAID_CARD)
    assert result["payment.payment_date"]
    assert result["payment.paid"]


def test_data_platnosci_does_not_confirm_a_due_date_of_a_paid_card_invoice() -> None:
    extracted = {**TOTALS, "payment": {"form": "1", "paid": True, "due_date": "2026-03-26"}}
    assert not grounded(extracted, PAID_CARD)["payment.due_date"]


@pytest.mark.parametrize(
    ("text", "paid"), [(UNPAID_TRANSFER, False), (PAID_CARD, True)], ids=["unpaid", "paid"]
)
def test_data_platnosci_never_confirms_both_dates(text: str, paid: bool) -> None:
    extracted = {
        **TOTALS,
        "payment": {
            "paid": paid,
            "due_date": "2026-03-26",
            "payment_date": "2026-03-26",
        },
    }
    result = grounded(extracted, text)
    assert not (result["payment.due_date"] and result["payment.payment_date"])


def test_a_paid_card_invoice_is_not_unpaid() -> None:
    extracted = {**TOTALS, "payment": {"form": "1", "paid": False}}
    assert not grounded(extracted, PAID_CARD)["payment.paid"]


# ------------------------------------------------------------------------ determinism


def test_the_same_input_gives_the_same_output() -> None:
    extracted = {**copy.deepcopy(SWAPPED), "number": NUMBER, "issue_date": "2026-09-27"}
    text = number_text(OWN_NUMBER_LINES["numer-faktury"], FOREIGN_LINES["klient"])
    first = ground_fields(extracted, text, ocr=False)
    assert ground_fields(copy.deepcopy(extracted), text, ocr=False) == first
    assert ground_fields(extracted, text + "", ocr=False) == first
    assert list(ground_fields(extracted, text, ocr=False)) == list(first)


def test_the_output_does_not_depend_on_the_hash_seed() -> None:
    extracted = {**copy.deepcopy(CORRECT), "number": NUMBER, "issue_date": "2026-09-27"}
    text = number_text(OWN_NUMBER_LINES["numer-faktury"], FOREIGN_LINES["klient"]) + STACKED
    script = (
        "import json, sys\n"
        "from digital_mailroom.extraction.grounding import ground_fields\n"
        "extracted, text = json.loads(sys.argv[1])\n"
        "print(repr(ground_fields(extracted, text, ocr=False)))\n"
    )
    outputs = {
        subprocess.run(  # noqa: S603 - this interpreter, a fixed script
            [sys.executable, "-c", script, json.dumps([extracted, text])],
            capture_output=True,
            text=True,
            check=True,
            env={**os.environ, "PYTHONHASHSEED": seed},
        ).stdout
        for seed in ("1", "2", "12345")
    }
    assert len(outputs) == 1


# ------------------------------------------------------ the project's synth generator

RECORDS = 4


@pytest.fixture(scope="module")
def generated() -> list[tuple[InvoiceRecord, str, str]]:
    """`(record, layout, text layer)` for the first records on every layout."""
    result = []
    for record in generate_invoice_records(count=RECORDS):
        for layout in PDF_LAYOUTS:
            outcome, text = pdf_layer.pdf_text(render_invoice_pdf(record, layout))
            assert outcome == "text" and text
            result.append((record, layout, text))
    return result


def dumped(record: InvoiceRecord) -> dict[str, Any]:
    data: dict[str, Any] = record.model_dump(mode="json")
    return data


def swap_parties(data: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(data)
    for field in ("name", "nip", "address_line1", "address_line2"):
        result["seller"][field], result["buyer"][field] = (
            data["buyer"][field],
            data["seller"][field],
        )
    return result


def each(
    generated: list[tuple[InvoiceRecord, str, str]],
    check: Callable[[InvoiceRecord, str, str], None],
) -> None:
    failures = []
    for record, layout, text in generated:
        try:
            check(record, layout, text)
        except AssertionError as error:
            failures.append(f"{record.number} / {layout}: {error}")
    assert not failures, "\n".join(failures)


def test_generated_invoices_confirm_their_number_parties_and_dates(
    generated: list[tuple[InvoiceRecord, str, str]],
) -> None:
    def check(record: InvoiceRecord, layout: str, text: str) -> None:
        result = ground_fields(dumped(record), text, ocr=False)
        for path in (
            "number",
            "issue_date",
            "seller.name",
            "seller.nip",
            "seller.address_line1",
            "seller.address_line2",
            "buyer.name",
            "buyer.nip",
            "buyer.address_line1",
            "buyer.address_line2",
            "payment.due_date",
        ):
            assert result[path].grounded, path

    each(generated, check)


def test_generated_invoices_do_not_confirm_swapped_parties(
    generated: list[tuple[InvoiceRecord, str, str]],
) -> None:
    def check(record: InvoiceRecord, layout: str, text: str) -> None:
        result = ground_fields(swap_parties(dumped(record)), text, ocr=False)
        for party in ("seller", "buyer"):
            for field in ("name", "nip", "address_line1", "address_line2"):
                assert not result[f"{party}.{field}"].grounded, f"{party}.{field}"

    each(generated, check)


@pytest.mark.parametrize("foreign", sorted(FOREIGN_LINES))
def test_generated_invoices_do_not_confirm_a_number_of_another_document(
    generated: list[tuple[InvoiceRecord, str, str]], foreign: str
) -> None:
    def check(record: InvoiceRecord, layout: str, text: str) -> None:
        extended = text + "\n" + FOREIGN_LINES[foreign] + "\n"
        data = {**dumped(record), "number": OTHER}
        assert not ground_fields(data, extended, ocr=False)["number"].grounded
        assert ground_fields(dumped(record), extended, ocr=False)["number"].grounded

    each(generated, check)


def test_generated_invoices_keep_their_number_whatever_the_foreign_line_s_place(
    generated: list[tuple[InvoiceRecord, str, str]],
) -> None:
    def check(record: InvoiceRecord, layout: str, text: str) -> None:
        extended = f"Klient nr {OTHER}\nDotyczy faktury nr {OTHER}\n{text}"
        assert ground_fields(dumped(record), extended, ocr=False)["number"].grounded
        data = {**dumped(record), "number": OTHER}
        assert not ground_fields(data, extended, ocr=False)["number"].grounded

    each(generated, check)


def test_generated_invoices_confirm_their_due_date_as_a_due_date_only(
    generated: list[tuple[InvoiceRecord, str, str]],
) -> None:
    def check(record: InvoiceRecord, layout: str, text: str) -> None:
        data = dumped(record)
        due = data["payment"]["due_date"]
        data["payment"]["payment_date"] = due
        result = ground_fields(data, text, ocr=False)
        assert result["payment.due_date"].grounded
        assert not result["payment.payment_date"].grounded

    each(generated, check)


def test_generated_text_is_grounded_the_same_each_time(
    generated: list[tuple[InvoiceRecord, str, str]],
) -> None:
    record, _, text = generated[0]
    first = ground_fields(dumped(record), text, ocr=False)
    assert ground_fields(dumped(record), text, ocr=False) == first


def test_a_grounding_is_a_plain_value() -> None:
    assert isinstance(
        ground_fields({"number": "1"}, "Faktura VAT nr 1", ocr=False)["number"], Grounding
    )
