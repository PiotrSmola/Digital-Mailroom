"""Acceptance tests for binding grounded values to their role (stage-3 review fixes).

Black-box: generated invoices go through the PDF text layer (the synth generator), the
correct record must come out approved and every single wrong reading must leave at least
one uncertain or rule-failed field. Hand-written OCR-like texts cover the party, date and
account roles; the last tests cover determinism (no state leaks between documents) and
speed on a long text.
"""

import copy
import random
import time
from collections.abc import Iterator
from functools import cache
from typing import Any

import pytest

from digital_mailroom.domain.rules.bank_account import generate_nrb
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.extraction.grounding import Grounding, ground_fields
from digital_mailroom.pipeline.stages.text import clean_text, pdf_text
from digital_mailroom.pipeline.stages.validate import field_state_findings, rule_findings
from digital_mailroom.tools.synth.records import (
    REFERENCE_DATE,
    generate_invoice_records,
    record_to_json,
)
from digital_mailroom.tools.synth.render_pdf import render_invoice_pdf

# Not the seeds of the measurement corpus (20261101, 777, 4242, 20261115, 99).
SEEDS = (31415, 2718, 161803, 8675309)
PER_SEED = 10

Doc = tuple[str, dict[str, Any], str]


@cache
def corpus() -> tuple[Doc, ...]:
    docs: list[Doc] = []
    for seed in SEEDS:
        for index, record in enumerate(generate_invoice_records(seed=seed, count=PER_SEED)):
            _kind, text = pdf_text(render_invoice_pdf(record))
            data = record_to_json(record)
            data.pop("defects")
            expected = Invoice.model_validate(data).model_dump(mode="json")
            docs.append((f"{seed}/{index}", expected, clean_text(text)))
    return tuple(docs)


def judge(data: dict[str, Any], text: str, *, ocr: bool = False) -> tuple[bool, list[str]]:
    """(approved, the fields and rules that did not pass)."""
    invoice = Invoice.model_validate(data)
    rules = rule_findings(invoice, reference_date=REFERENCE_DATE, duplicates=[])
    extracted = invoice.model_dump(mode="json")
    groundings = ground_fields(extracted, text, ocr=ocr)
    fields = field_state_findings(extracted, rules, from_xml=False, groundings=groundings)
    findings = (*rules, *fields)
    return all(f.passed for f in findings), [
        str(getattr(f, "field", None) or f.code) for f in findings if not f.passed
    ]


# ------------------------------------------------------------ generated invoices


def test_the_corpus_is_big_enough() -> None:
    assert len(corpus()) == len(SEEDS) * PER_SEED


def test_the_correct_record_is_approved() -> None:
    failures: dict[str, list[str]] = {}
    for name, data, text in corpus():
        approved, bad = judge(data, text)
        if not approved:
            failures[name] = bad
    assert not failures


def _swap_names(data: dict[str, Any], text: str) -> tuple[dict[str, Any], str] | None:
    lines = data["lines"]
    if len(lines) < 2 or lines[0]["name"] == lines[1]["name"]:
        return None
    lines[0]["name"], lines[1]["name"] = lines[1]["name"], lines[0]["name"]
    return data, text


def _swap_quantities(data: dict[str, Any], text: str) -> tuple[dict[str, Any], str] | None:
    lines = data["lines"]
    if len(lines) < 2 or lines[0]["quantity"] == lines[1]["quantity"]:
        return None
    lines[0]["quantity"], lines[1]["quantity"] = lines[1]["quantity"], lines[0]["quantity"]
    return data, text


def _due_is_sale(data: dict[str, Any], text: str) -> tuple[dict[str, Any], str] | None:
    if data["payment"]["due_date"] in (None, data["sale_date"]):
        return None
    data["payment"]["due_date"] = data["sale_date"]
    return data, text


def _seller_nip_is_buyer_nip(data: dict[str, Any], text: str) -> tuple[dict[str, Any], str] | None:
    if data["seller"]["nip"] == data["buyer"]["nip"]:
        return None
    data["seller"]["nip"] = data["buyer"]["nip"]
    return data, text


def _swap_party_names(data: dict[str, Any], text: str) -> tuple[dict[str, Any], str] | None:
    seller, buyer = data["seller"], data["buyer"]
    if seller["name"] == buyer["name"]:
        return None
    seller["name"], buyer["name"] = buyer["name"], seller["name"]
    return data, text


def _unlabelled_second_account(
    data: dict[str, Any], text: str
) -> tuple[dict[str, Any], str] | None:
    if not data["payment"].get("bank_account"):
        return None
    other = generate_nrb(random.Random(data["number"]))
    if other == data["payment"]["bank_account"]:
        return None
    grouped = other[:2] + " " + " ".join(other[i : i + 4] for i in range(2, 26, 4))
    data["payment"]["bank_account"] = other
    return data, text + f"\nRef. {grouped}\n"


def _paid_on_unpaid(data: dict[str, Any], text: str) -> tuple[dict[str, Any], str] | None:
    if data["payment"].get("paid"):
        return None
    data["payment"]["paid"] = True
    data["payment"]["payment_date"] = data["issue_date"]
    return data, text


def _zw_as_zero_kr(data: dict[str, Any], text: str) -> tuple[dict[str, Any], str] | None:
    if not any(line["vat_rate"] == "zw" for line in data["lines"]):
        return None
    for line in data["lines"]:
        if line["vat_rate"] == "zw":
            line["vat_rate"] = "0 KR"
    for row in data["rate_totals"]:
        if row["rate"] == "zw":
            row["rate"] = "0 KR"
    data["exemption_basis"] = None
    return data, text


PERTURBATIONS = {
    "line names 0/1 swapped": _swap_names,
    "line quantities 0/1 swapped": _swap_quantities,
    "due_date := sale_date": _due_is_sale,
    "seller.nip := buyer.nip": _seller_nip_is_buyer_nip,
    "seller.name <-> buyer.name": _swap_party_names,
    "unlabelled second NRB": _unlabelled_second_account,
    "paid on an unpaid invoice": _paid_on_unpaid,
    "zw read as 0 KR": _zw_as_zero_kr,
}


def _perturbed(name: str) -> Iterator[tuple[str, dict[str, Any], str]]:
    for label, data, text in corpus():
        result = PERTURBATIONS[name](copy.deepcopy(data), text)
        if result is not None:
            yield label, result[0], result[1]


@pytest.mark.parametrize("name", list(PERTURBATIONS))
def test_a_single_wrong_reading_is_never_approved(name: str) -> None:
    applied = 0
    approved: list[str] = []
    for label, data, text in _perturbed(name):
        applied += 1
        try:
            ok, _bad = judge(data, text)
        except ValueError:  # the model refuses the reading outright: not approved either
            continue
        if ok:
            approved.append(label)
    assert applied >= 3, f"the corpus has too few invoices for {name!r}"
    assert not approved, approved


# ------------------------------------------------- hand-written OCR-like texts

SELLER = {
    "name": "Hotel Janowiak sp. z o.o.",
    "nip": "4188250302",
    "address_line1": "al. Główna 406",
    "address_line2": "79-104 Skierniewice",
}
BUYER = {
    "name": "Centrum Szkoleń Wektra",
    "nip": "5832741092",
    "address_line1": "ul. Wektorowa 12",
    "address_line2": "90-361 Łódź",
}

SIDE_BY_SIDE = (
    "SPRZEDAWCA NABYWCA\n"
    "Hotel Janowiak sp. z o.o. Centrum Szkoleń Wektra\n"
    "al. Glowna 406 ul. Wektorowa 12\n"
    "79-104 Skierniewice 90-361 Lodz\n"
    "NIP: 418-825-03-02 NIP: 583-274-10-92\n"
    "Lp. Nazwa towaru\n"
)
LABELLED_COLUMNS = (
    "SPRZEDAWCA NABYWCA\n"
    "Nazwa: Hotel Janowiak sp. z o.o. Nazwa: Centrum Szkoleń Wektra\n"
    "Końcowy fragment nazwy i kontakt do obu stron\n"
    "Adres: al. Główna 406 Adres: ul. Wektorowa 12\n"
    "Pokój 1 Pokój 2\n"
    "Budynek A Budynek B\n"
    "Piętro 1 Piętro 2\n"
    "79-104 Skierniewice 90-361 Łódź\n"
    "NIP: 418-825-03-02 NIP: 583-274-10-92\n"
    "Lp. Nazwa towaru\n"
)
STACKED = (
    "SPRZEDAWCA\nHotel Janowiak sp. z o.o.\nal. Glowna 406\n79-104 Skierniewice\n"
    "NIP: 418-825-03-02\n"
    "NABYWCA\nCentrum Szkolen Wektra\nul. Wektorowa 12\n90-361 Lodz\nNIP: 583-274-10-92\n"
    "Lp. Nazwa towaru\n"
)
NO_LABEL = (
    "Hotel Janowiak sp. z o.o.\nal. Glowna 406\n79-104 Skierniewice\nNIP: 418-825-03-02\n"
    "Centrum Szkolen Wektra\nul. Wektorowa 12\n90-361 Lodz\nNIP: 583-274-10-92\n"
)


def ground(data: dict[str, Any], text: str, *, ocr: bool = True) -> dict[str, Grounding]:
    return ground_fields(data, text, ocr=ocr)


@pytest.mark.parametrize("text", [SIDE_BY_SIDE, STACKED, LABELLED_COLUMNS])
def test_each_party_is_grounded_in_its_own_section(text: str) -> None:
    result = ground({"seller": SELLER, "buyer": BUYER}, text)
    assert result["seller.nip"].grounded
    assert result["buyer.nip"].grounded
    assert result["seller.name"].grounded
    assert result["buyer.name"].grounded
    assert result["seller.address_line1"].grounded
    assert result["buyer.address_line1"].grounded


@pytest.mark.parametrize("text", [SIDE_BY_SIDE, STACKED, LABELLED_COLUMNS])
def test_swapped_parties_are_not_grounded(text: str) -> None:
    result = ground({"seller": BUYER, "buyer": SELLER}, text)
    for path in (
        "seller.nip",
        "buyer.nip",
        "seller.name",
        "buyer.name",
        "seller.address_line1",
        "buyer.address_line1",
    ):
        assert not result[path].grounded, path


def test_swapped_nips_without_party_labels_are_never_wrongly_contradicted_as_missing() -> None:
    # Without labels the text cannot tell the parties apart: whatever grounding says, a
    # value printed in the text must not be reported as grounded for a non-printed one.
    result = ground({"seller": {"nip": "1234563218"}}, NO_LABEL)
    assert not result["seller.nip"].grounded


def test_the_correct_parties_without_labels_do_not_crash() -> None:
    result = ground({"seller": SELLER, "buyer": BUYER}, NO_LABEL)
    assert set(result) >= {"seller.nip", "buyer.nip"}


def test_a_nip_of_the_other_party_is_not_grounded_in_side_by_side_columns() -> None:
    result = ground({"seller": {"nip": BUYER["nip"]}}, SIDE_BY_SIDE)
    assert not result["seller.nip"].grounded


DATES: dict[str, Any] = {
    "issue_date": "2026-03-12",
    "sale_date": "2026-03-12",
    "payment": {"due_date": "2026-03-26"},
}


def test_a_combined_label_confirms_both_equal_dates() -> None:
    text = "Data wystawienia i sprzedazy: 12.03.2026\nTermin platnosci: 26.03.2026\n"
    result = ground(DATES, text)
    assert result["issue_date"].grounded
    assert result["sale_date"].grounded
    assert result["payment.due_date"].grounded


def test_a_combined_label_with_diacritics_confirms_both_equal_dates() -> None:
    text = "Data wystawienia i sprzedaży: 12.03.2026\nTermin płatności: 26.03.2026\n"
    result = ground(DATES, text, ocr=False)
    assert result["issue_date"].grounded
    assert result["sale_date"].grounded


def test_a_due_date_equal_to_the_sale_date_is_not_confirmed_by_the_sale_date() -> None:
    text = (
        "Data wystawienia: 12.03.2026\nData sprzedaży: 10.03.2026\nTermin płatności: 26.03.2026\n"
    )
    data = {
        "issue_date": "2026-03-12",
        "sale_date": "2026-03-10",
        "payment": {"due_date": "2026-03-10"},
    }
    assert not ground(data, text, ocr=False)["payment.due_date"].grounded


def test_a_date_under_its_own_label_is_grounded_wherever_the_other_dates_are() -> None:
    text = (
        "Termin płatności: 26.03.2026\nData sprzedaży: 10.03.2026\nData wystawienia: 12.03.2026\n"
    )
    data = {
        "issue_date": "2026-03-12",
        "sale_date": "2026-03-10",
        "payment": {"due_date": "2026-03-26"},
    }
    result = ground(data, text, ocr=False)
    assert all(g.grounded for g in result.values())


def test_a_date_with_a_missing_label_is_grounded_outside_the_other_windows() -> None:
    text = "Faktura VAT 12.03.2026" + "\n" * 30 + "Termin płatności: 26.03.2026\n"
    result = ground({"issue_date": "2026-03-12"}, text, ocr=False)
    assert result["issue_date"].grounded


def test_a_date_inside_another_dates_window_is_not_grounded() -> None:
    text = "Termin płatności: 26.03.2026\n"
    result = ground({"issue_date": "2026-03-26"}, text, ocr=False)
    assert not result["issue_date"].grounded


@pytest.mark.parametrize("ocr", [False, True])
def test_date_grid_attaches_values_to_their_columns(ocr: bool) -> None:
    text = "Data wystawienia: Data sprzedaży:\n12.03.2026 10.03.2026\nTermin płatności: 26.03.2026"
    data = {**DATES, "sale_date": "2026-03-10"}
    actual = ground(data, text, ocr=ocr)
    assert all(result.grounded for result in actual.values())
    assert actual["issue_date"].evidence is not None
    assert actual["issue_date"].evidence.text == "12.03.2026"

    swapped = {**data, "issue_date": data["sale_date"], "sale_date": data["issue_date"]}
    actual = ground(swapped, text, ocr=ocr)
    assert not actual["issue_date"].grounded and not actual["sale_date"].grounded


def test_incomplete_date_grid_does_not_confirm_either_date() -> None:
    text = "Data wystawienia: Data sprzedaży:\n12.03.2026"
    data = {**DATES, "payment": {"due_date": "2026-03-12"}}
    assert not any(result.grounded for result in ground(data, text, ocr=False).values())


ACCOUNT = "61109010140000071219812874"
OTHER = "10723537802181567814549928"


def test_with_two_valid_accounts_only_the_labelled_one_counts() -> None:
    text = (
        "Dane klienta: 10 7235 3780 2181 5678 1454 9928\n"
        "Numer rachunku: 61 1090 1014 0000 0712 1981 2874\n"
    )
    assert ground({"payment": {"bank_account": ACCOUNT}}, text)["payment.bank_account"].grounded
    assert not ground({"payment": {"bank_account": OTHER}}, text)["payment.bank_account"].grounded


def test_only_the_first_account_after_the_label_counts() -> None:
    text = "Numer rachunku: 61 1090 1014 0000 0712 1981 2874 10 7235 3780 2181 5678 1454 9928\n"
    assert ground({"payment": {"bank_account": ACCOUNT}}, text)["payment.bank_account"].grounded
    assert not ground({"payment": {"bank_account": OTHER}}, text)["payment.bank_account"].grounded


def test_a_row_value_counts_only_in_the_row_of_a_grounded_name() -> None:
    text = "Lp. Nazwa Ilosc Cena\n1 Wynajem sali 2 szt 150,00\n2 Catering 7 szt 35,00\n"
    ok = {
        "lines": [{"name": "Wynajem sali", "quantity": "2"}, {"name": "Catering", "quantity": "7"}]
    }
    swapped = {
        "lines": [{"name": "Wynajem sali", "quantity": "7"}, {"name": "Catering", "quantity": "2"}]
    }
    right = ground(ok, text)
    assert right["lines[0].quantity"].grounded and right["lines[1].quantity"].grounded
    wrong = ground(swapped, text)
    assert not wrong["lines[0].quantity"].grounded
    assert not wrong["lines[1].quantity"].grounded


def test_paid_needs_proof() -> None:
    text = "Razem brutto: 1 291,50 PLN\nTermin platnosci: 26.03.2026\nDo zaplaty: 1 291,50 PLN\n"
    data = {"payment": {"paid": True}, "totals": {"gross": "1291.50"}}
    assert not ground(data, text)["payment.paid"].grounded


# ------------------------------------------------------------------ determinism


def _snapshot(data: dict[str, Any], text: str, *, ocr: bool) -> dict[str, Grounding]:
    return ground_fields(copy.deepcopy(data), text, ocr=ocr)


def test_grounding_twice_gives_the_same_result() -> None:
    data = {"seller": SELLER, "buyer": BUYER, **DATES}
    first = _snapshot(data, SIDE_BY_SIDE, ocr=True)
    assert _snapshot(data, SIDE_BY_SIDE, ocr=True) == first


def test_documents_in_sequence_do_not_leak_into_each_other() -> None:
    a = {"seller": SELLER, "buyer": BUYER}
    b = {"seller": BUYER, "buyer": SELLER}
    alone_a = _snapshot(a, SIDE_BY_SIDE, ocr=True)
    alone_b = _snapshot(b, STACKED, ocr=True)
    # Interleaved, and with the same texts reused for the opposite data.
    for _ in range(2):
        assert _snapshot(b, SIDE_BY_SIDE, ocr=True) != alone_a
        assert _snapshot(a, SIDE_BY_SIDE, ocr=True) == alone_a
        assert _snapshot(b, STACKED, ocr=True) == alone_b


def test_generated_documents_in_sequence_are_stable() -> None:
    docs = corpus()[:6]
    first = [ground_fields(data, text, ocr=False) for _l, data, text in docs]
    again = [ground_fields(data, text, ocr=False) for _l, data, text in reversed(docs)]
    assert first == list(reversed(again))


# ------------------------------------------------------------------ performance


def test_a_long_ocr_text_with_many_repeated_short_words_grounds_quickly() -> None:
    filler = " ".join(["a", "w", "na", "do", "i", "z", "ul", "sp"] * 6000)
    text = SIDE_BY_SIDE + filler + "\nData wystawienia: 12.03.2026\n"
    assert len(text) >= 50_000
    data = {
        "seller": {**SELLER, "name": "a w na do i z ul sp Hotel"},
        "buyer": BUYER,
        "lines": [{"name": "a w na do i z ul sp wynajem sali", "quantity": "2"}],
        **DATES,
    }
    # Measure the synchronous CPU cost without CI scheduling delays.
    started = time.process_time()
    ground_fields(data, text, ocr=True)
    assert time.process_time() - started < 2.0
