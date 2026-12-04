"""Independent content checks of the invoice PDF renderer (QA of stage 1).

Oracles here are written separately from `render_pdf.py`: an explicit table plus an own
Polish number-to-words implementation, own money/NIP/NRB/date formatting, and records
built from raw dicts with own arithmetic. Only public attributes of the record are read.
"""

import hashlib
import os
import random
import re
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pypdfium2
import pytest

import digital_mailroom
from digital_mailroom.tools.synth.catalogue import LEGAL_FORMS, SELLER_KINDS
from digital_mailroom.tools.synth.records import (
    InvoiceRecord,
    PaymentForm,
    VatRate,
    generate_invoice_records,
)
from digital_mailroom.tools.synth.render_pdf import (
    PDF_LAYOUTS,
    _html_to_pdf,
    amount_in_words,
    format_amount,
    format_date,
    format_quantity,
    format_rate,
    number_in_words,
    render_invoice_html,
    render_invoice_pdf,
)

Data = dict[str, Any]
LineSpec = tuple[str, str, str, str, str]  # name, unit, quantity, unit price, rate code

SPACE_LOOKALIKES = "".join(chr(code) for code in (0xA0, 0x202F, 0x2009, 0x2007, 0x2002, 0x2003))

# ----------------------------------------------------------------------- oracles

_WORDS = {
    0: "zero", 1: "jeden", 2: "dwa", 3: "trzy", 4: "cztery", 5: "pięć", 6: "sześć",
    7: "siedem", 8: "osiem", 9: "dziewięć", 10: "dziesięć", 11: "jedenaście",
    12: "dwanaście", 13: "trzynaście", 14: "czternaście", 15: "piętnaście",
    16: "szesnaście", 17: "siedemnaście", 18: "osiemnaście", 19: "dziewiętnaście",
    20: "dwadzieścia", 30: "trzydzieści", 40: "czterdzieści", 50: "pięćdziesiąt",
    60: "sześćdziesiąt", 70: "siedemdziesiąt", 80: "osiemdziesiąt", 90: "dziewięćdziesiąt",
    100: "sto", 200: "dwieście", 300: "trzysta", 400: "czterysta", 500: "pięćset",
    600: "sześćset", 700: "siedemset", 800: "osiemset", 900: "dziewięćset",
}  # fmt: skip


def _form(count: int, one: str, few: str, many: str) -> str:
    if count == 1:
        return one
    if 2 <= count % 10 <= 4 and not 12 <= count % 100 <= 14:
        return few
    return many


def _under_1000(n: int) -> list[str]:
    parts: list[str] = []
    if n >= 100:
        parts.append(_WORDS[n // 100 * 100])
    rest = n % 100
    if rest >= 20:
        parts.append(_WORDS[rest // 10 * 10])
        rest %= 10
    if rest:
        parts.append(_WORDS[rest])
    return parts


def oracle_words(n: int) -> str:
    if n == 0:
        return "zero"
    millions, thousands, rest = n // 1_000_000, n // 1000 % 1000, n % 1000
    parts: list[str] = []
    if millions:
        if millions == 1:
            parts.append("milion")
        else:
            parts += _under_1000(millions)
            parts.append(_form(millions, "milion", "miliony", "milionów"))
    if thousands:
        if thousands == 1:
            parts.append("tysiąc")
        else:
            parts += _under_1000(thousands)
            parts.append(_form(thousands, "tysiąc", "tysiące", "tysięcy"))
    parts += _under_1000(rest)
    return " ".join(parts)


def oracle_amount_words(value: Decimal) -> str:
    cents = int((value * 100).to_integral_value())
    zloty, grosze = divmod(cents, 100)
    return f"{oracle_words(zloty)} {_form(zloty, 'złoty', 'złote', 'złotych')} {grosze:02d}/100"


def money(value: Decimal, min_places: int = 2) -> str:
    text = format(value, "f")
    whole, _, frac = text.partition(".")
    frac = frac.ljust(min_places, "0")
    grouped = f"{int(whole):,}".replace(",", " ")
    return grouped + ("," + frac if frac else "")


def quantity(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    whole, _, frac = text.partition(".")
    return f"{int(whole):,}".replace(",", " ") + ("," + frac if frac else "")


def nip_text(nip: str) -> str:
    return f"{nip[:3]}-{nip[3:6]}-{nip[6:8]}-{nip[8:]}"


def nrb_text(nrb: str) -> str:
    return " ".join([nrb[:2]] + [nrb[i : i + 4] for i in range(2, 26, 4)])


def date_text(value: date) -> str:
    return f"{value.day:02d}.{value.month:02d}.{value.year}"


def rate_text(code: str) -> str:
    return code if code == "zw" else f"{code}%"


# FA(3) TFormaPlatnosci
PAYMENT_NAMES = {
    "1": "gotówka", "2": "karta", "3": "bon", "4": "czek",
    "5": "kredyt", "6": "przelew", "7": "mobilna",
}  # fmt: skip


def norm(text: str) -> str:
    return " ".join(text.split())


def squash(text: str) -> str:
    # pdfium reports a hyphen that ends a line as U+FFFE.
    return "".join(text.replace("\ufffe", "-").split())


# ------------------------------------------------------------------ record builder

_RATE_ORDER = ("23", "8", "5", "zw")
_RATE_PERCENT = {"23": 23, "8": 8, "5": 5, "zw": 0}
_NRB = "61109010140000071219812874"


def _half_up(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def build_record(
    lines: list[LineSpec],
    *,
    form: str = "6",
    account: str | None = _NRB,
    seller_name: str | None = None,
    buyer_name: str | None = None,
    number: str | None = None,
    place: str | None = None,
    seller_address: tuple[str, str] | None = None,
    exemption_basis: str = "art. 43 ust. 1 pkt 37 ustawy o VAT",
) -> InvoiceRecord:
    data: Data = generate_invoice_records(count=1)[0].model_dump(mode="json")
    data["lines"] = []
    nets: dict[str, Decimal] = {}
    for position, (name, unit, qty, price, rate) in enumerate(lines, start=1):
        net = _half_up(Decimal(qty) * Decimal(price))
        nets[rate] = nets.get(rate, Decimal("0.00")) + net
        data["lines"].append(
            {
                "position": position,
                "name": name,
                "unit": unit,
                "quantity": qty,
                "unit_net_price": price,
                "net_value": str(net),
                "vat_rate": rate,
            }
        )
    data["rate_totals"] = []
    total_net = total_vat = Decimal("0.00")
    for rate in _RATE_ORDER:
        if rate in nets:
            vat = _half_up(nets[rate] * _RATE_PERCENT[rate] / 100)
            data["rate_totals"].append({"rate": rate, "net": str(nets[rate]), "vat": str(vat)})
            total_net += nets[rate]
            total_vat += vat
    data["total_net"], data["total_vat"] = str(total_net), str(total_vat)
    data["total_gross"] = str(total_net + total_vat)
    data["exemption_basis"] = exemption_basis if "zw" in nets else None
    data["payment"]["form"] = form
    data["payment"]["bank_account"] = account
    if seller_name:
        data["seller"]["name"] = seller_name
    if buyer_name:
        data["buyer"]["name"] = buyer_name
    if number:
        data["number"] = number
    if place:
        data["place_of_issue"] = place
    if seller_address:
        data["seller"]["address_line1"], data["seller"]["address_line2"] = seller_address
    return InvoiceRecord.model_validate(data)


SIMPLE_LINES: list[LineSpec] = [("Usługa testowa", "usł.", "1", "100", "23")]


# ------------------------------------------------------------------ pdf helpers


def pdf_pages(pdf: bytes) -> list[str]:
    document = pypdfium2.PdfDocument(pdf)
    try:
        return [page.get_textpage().get_text_range() for page in document]
    finally:
        document.close()


def pdf_text(pdf: bytes) -> str:
    pages = pdf_pages(pdf)
    assert len(pages) == 1
    return pages[0]


def expected_fragments(record: InvoiceRecord, *, layout: str) -> tuple[list[str], list[str]]:
    """(strict, free): strings that must appear in the text layer.

    Strict ones are numbers, dates, ids and labels, compared with whitespace normalised
    (so a wrong digit grouping fails). Free ones contain record text that may wrap onto
    the next line anywhere, so they are compared with all whitespace removed.
    """
    itemized = layout == "itemized"
    strict = [
        f"Faktura VAT nr {record.number}",
        f"NIP: {nip_text(record.seller.nip)}",
        f"NIP: {nip_text(record.buyer.nip)}",
    ]
    if itemized:
        # Its own wording for the payment terms and the amount due.
        strict += [
            f"Sposób zapłaty: {PAYMENT_NAMES[record.payment.form.value]}; "
            f"termin zapłaty {date_text(record.payment.due_date)}",
            f"Kwota do zapłaty: {money(record.total_gross)} PLN",
        ]
    else:
        strict += [
            f"Termin płatności: {date_text(record.payment.due_date)}",
            f"Forma płatności: {PAYMENT_NAMES[record.payment.form.value]}",
            f"Razem do zapłaty: {money(record.total_gross)} PLN",
        ]
    if itemized:
        # The VAT summary is transposed: a column per rate, then the totals.
        rates = record.rate_totals
        strict += [
            " ".join(["Stawka VAT", *(rate_text(t.rate.value) for t in rates), "Razem"]),
            " ".join(["Netto", *(money(t.net) for t in rates), money(record.total_net)]),
            " ".join(["VAT", *(money(t.vat) for t in rates), money(record.total_vat)]),
            " ".join(["Brutto", *(money(t.net + t.vat) for t in rates), money(record.total_gross)]),
        ]
    else:
        strict.append(
            f"Razem {money(record.total_net)} {money(record.total_vat)} {money(record.total_gross)}"
        )
    if layout == "date_grid":
        strict.append(
            f"Data wystawienia: Data sprzedaży: "
            f"{date_text(record.issue_date)} {date_text(record.sale_date)}"
        )
    else:
        strict += [
            f"Data wystawienia: {date_text(record.issue_date)}",
            f"Data sprzedaży: {date_text(record.sale_date)}",
        ]
    if layout == "party_columns":
        strict += ["Nazwa:", "Adres:"]
    free = [
        f"Miejsce wystawienia:{record.place_of_issue}",
        record.seller.name,
        record.buyer.name,
        record.seller.address_line1,
        record.seller.address_line2,
        f"{'Kwotasłownie' if itemized else 'Słownie'}:{oracle_amount_words(record.total_gross)}",
    ]
    for line in record.lines:
        code = line.vat_rate.value
        strict += [money(line.unit_net_price), money(line.net_value), quantity(line.quantity)]
        if itemized:
            free.append(
                f"{line.position}{line.name}Ilość:{quantity(line.quantity)}{line.unit}"
                f"Cenajedn.netto:{money(line.unit_net_price)}"
                f"Wartośćnetto:{money(line.net_value)}VAT:{rate_text(code)}"
            )
            continue
        free.append(
            f"{line.position}{line.name}{line.unit}{quantity(line.quantity)}"
            f"{money(line.unit_net_price)}{money(line.net_value)}{rate_text(code)}"
        )
    for total in record.rate_totals if not itemized else ():
        gross = total.net + total.vat
        strict.append(
            f"{rate_text(total.rate.value)} {money(total.net)} {money(total.vat)} {money(gross)}"
        )
    account_label, exemption_label = _payment_labels(layout)
    if record.payment.bank_account is not None:
        strict.append(f"{account_label}: {nrb_text(record.payment.bank_account)}")
    if record.exemption_basis is not None:
        free.append(f"{exemption_label}:{record.exemption_basis}")
    return strict, free


def _payment_labels(layout: str) -> tuple[str, str]:
    """The labels of the bank account and of the VAT exemption basis."""
    if layout == "itemized":
        return "Nr konta", "Sprzedaż zwolniona z VAT na podstawie"
    return "Numer rachunku", "Podstawa zwolnienia z VAT (zw)"


def assert_text_layer(record: InvoiceRecord, pdf: bytes, *, layout: str = "basic") -> str:
    text = norm(pdf_text(pdf))
    squashed = squash(text)
    strict, free = expected_fragments(record, layout=layout)
    assert [f for f in strict if norm(f) not in text] == []
    assert [f for f in free if squash(f) not in squashed] == []
    account_label, exemption_label = _payment_labels(layout)
    if record.payment.bank_account is None:
        assert account_label not in text
    if record.exemption_basis is None:
        assert exemption_label not in text
    return text


# ----------------------------------------------------------- amount in words


WORD_TABLE = [
    ("0.01", "zero złotych 01/100"),
    ("0.99", "zero złotych 99/100"),
    ("1.00", "jeden złoty 00/100"),
    ("2.00", "dwa złote 00/100"),
    ("3.00", "trzy złote 00/100"),
    ("4.00", "cztery złote 00/100"),
    ("5.00", "pięć złotych 00/100"),
    ("11.00", "jedenaście złotych 00/100"),
    ("12.00", "dwanaście złotych 00/100"),
    ("14.00", "czternaście złotych 00/100"),
    ("21.00", "dwadzieścia jeden złotych 00/100"),
    ("22.00", "dwadzieścia dwa złote 00/100"),
    ("25.00", "dwadzieścia pięć złotych 00/100"),
    ("100.00", "sto złotych 00/100"),
    ("101.00", "sto jeden złotych 00/100"),
    ("112.00", "sto dwanaście złotych 00/100"),
    ("122.50", "sto dwadzieścia dwa złote 50/100"),
    ("1000.00", "tysiąc złotych 00/100"),
    ("1001.00", "tysiąc jeden złotych 00/100"),
    ("2000.00", "dwa tysiące złotych 00/100"),
    ("5000.00", "pięć tysięcy złotych 00/100"),
    ("12000.00", "dwanaście tysięcy złotych 00/100"),
    ("21000.00", "dwadzieścia jeden tysięcy złotych 00/100"),
    ("22000.00", "dwadzieścia dwa tysiące złotych 00/100"),
    ("112000.00", "sto dwanaście tysięcy złotych 00/100"),
    ("12345.67", "dwanaście tysięcy trzysta czterdzieści pięć złotych 67/100"),
    ("1000000.00", "milion złotych 00/100"),
    ("1000001.00", "milion jeden złotych 00/100"),
    ("2000000.00", "dwa miliony złotych 00/100"),
    ("5000000.00", "pięć milionów złotych 00/100"),
    ("12000000.00", "dwanaście milionów złotych 00/100"),
    ("22000000.00", "dwadzieścia dwa miliony złotych 00/100"),
    (
        "1234567.89",
        "milion dwieście trzydzieści cztery tysiące pięćset sześćdziesiąt siedem złotych 89/100",
    ),
    (
        "999999999.99",
        "dziewięćset dziewięćdziesiąt dziewięć milionów dziewięćset dziewięćdziesiąt dziewięć "
        "tysięcy dziewięćset dziewięćdziesiąt dziewięć złotych 99/100",
    ),
]  # fmt: skip


@pytest.mark.parametrize(("value", "expected"), WORD_TABLE)
def test_amount_in_words_table(value: str, expected: str) -> None:
    assert amount_in_words(Decimal(value)) == expected


def test_amount_in_words_zero() -> None:
    assert amount_in_words(Decimal("0.00")) == "zero złotych 00/100"


@pytest.mark.parametrize(("value", "expected"), WORD_TABLE)
def test_own_oracle_agrees_with_the_table(value: str, expected: str) -> None:
    assert oracle_amount_words(Decimal(value)) == expected


def test_amount_in_words_matches_oracle_on_many_values() -> None:
    rng = random.Random(7)
    zloty = [*range(0, 2200), *(rng.randrange(0, 1_000_000_000) for _ in range(3000))]
    zloty += [10**k + d for k in range(3, 9) for d in (-1, 0, 1)]
    for z in zloty:
        grosze = rng.randrange(100)
        value = Decimal(z) + Decimal(grosze) / 100
        assert amount_in_words(value) == oracle_amount_words(value), value


def test_number_in_words_matches_oracle() -> None:
    for n in [*range(0, 1500), 12_000, 999_999, 1_000_000, 123_456_789, 999_999_999]:
        assert number_in_words(n) == oracle_words(n)


def test_amount_in_words_accepts_amounts_without_trailing_zeros() -> None:
    assert amount_in_words(Decimal("1.5")) == "jeden złoty 50/100"
    assert amount_in_words(Decimal("3")) == "trzy złote 00/100"


@pytest.mark.parametrize("value", ["-1.00", "1.005", "0.001"])
def test_amount_in_words_rejects_bad_amounts(value: str) -> None:
    with pytest.raises(ValueError, match="non-negative"):
        amount_in_words(Decimal(value))


def test_amount_in_words_documented_upper_limit() -> None:
    with pytest.raises(ValueError, match="out of range"):
        amount_in_words(Decimal("1000000000.00"))


# ------------------------------------------------------------ number formatting


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("0", "0,00"),
        ("100", "100,00"),
        ("1000", "1 000,00"),
        ("10.5", "10,50"),
        ("999999.99", "999 999,99"),
        ("12345678.9", "12 345 678,90"),
        ("0.125", "0,125"),
        ("1234.56789", "1 234,56789"),
        ("-0.50", "-0,50"),
    ],
)
def test_format_amount_oracle(value: str, expected: str) -> None:
    assert format_amount(Decimal(value)) == expected
    if not value.startswith("-"):
        assert expected == money(Decimal(value))


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1", "1"),
        ("10", "10"),
        ("100.000", "100"),
        ("1E+3", "1 000"),
        ("2.500000", "2,5"),
        ("1000.5", "1 000,5"),
        ("0.000001", "0,000001"),
        ("0.50", "0,5"),
        ("1234567", "1 234 567"),
    ],
)
def test_format_quantity_oracle(value: str, expected: str) -> None:
    assert format_quantity(Decimal(value)) == expected


@pytest.mark.parametrize("value", ["1234567.89", "1000", "99999.5", "2.5", "40000"])
def test_numbers_use_plain_ascii_spaces_only(value: str) -> None:
    for text in (format_amount(Decimal(value)), format_quantity(Decimal(value))):
        assert not any(c in text for c in SPACE_LOOKALIKES)
        assert all(c.isdigit() or c in " ,-" for c in text)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (date(2026, 1, 5), "05.01.2026"),
        (date(2026, 11, 15), "15.11.2026"),
        (date(2026, 12, 31), "31.12.2026"),
        (date(2028, 2, 29), "29.02.2028"),
    ],
)
def test_format_date(value: date, expected: str) -> None:
    assert format_date(value) == expected


@pytest.mark.parametrize(("code", "label"), [("23", "23%"), ("8", "8%"), ("5", "5%"), ("zw", "zw")])
def test_format_rate_labels(code: str, label: str) -> None:
    assert format_rate(VatRate(code)) == label


def test_html_has_no_unicode_space_lookalikes_and_formats_the_numbers() -> None:
    record = build_record(
        [
            ("Towar A", "szt.", "2.50", "1234.5", "23"),
            ("Towar B", "kpl.", "1000", "0.125", "8"),
        ]
    )
    html = render_invoice_html(record)
    assert not any(c in html for c in SPACE_LOOKALIKES)
    assert "2,5" in html
    assert "1 234,50" in html
    assert "0,125" in html
    assert nip_text(record.buyer.nip) in html
    assert nrb_text(_NRB) in html
    assert "2.5" not in html
    assert "1234.5" not in html


# ------------------------------------------------------------- text-layer oracle


@pytest.fixture(scope="module")
def sample_records() -> list[InvoiceRecord]:
    out: list[InvoiceRecord] = []
    for seed in (1, 20261115, 424242, 7, 99):
        out += generate_invoice_records(seed=seed, count=8)
    return out


def test_sample_covers_every_rate_and_line_count(sample_records: list[InvoiceRecord]) -> None:
    rates = {line.vat_rate.value for r in sample_records for line in r.lines}
    assert {"23", "8", "5"} <= rates
    assert any(r.exemption_basis for r in sample_records)
    assert len({len(r.lines) for r in sample_records}) >= 4


@pytest.mark.slow
def test_text_layer_of_generated_records(sample_records: list[InvoiceRecord]) -> None:
    for record in sample_records:
        assert_text_layer(record, render_invoice_pdf(record))


def test_text_layer_of_a_multi_rate_exempt_invoice() -> None:
    record = build_record(
        [
            ("Wynajem sali", "godz.", "12.5", "250.00", "23"),
            ("Obiad", "os.", "40", "75", "8"),
            ("Podręcznik", "szt.", "300", "65.50", "5"),
            ("Ubezpieczenie NNW", "os.", "80", "45", "zw"),
            ("Druk", "szt.", "2000", "0.35", "23"),
            ("Kawa", "os.", "7", "15.75", "8"),
        ]
    )
    text = assert_text_layer(record, render_invoice_pdf(record))
    assert "art. 43 ust. 1 pkt 37 ustawy o VAT" in text
    assert [t.rate.value for t in record.rate_totals] == ["23", "8", "5", "zw"]


@pytest.mark.parametrize("code", sorted(PAYMENT_NAMES))
def test_every_payment_form_with_and_without_account(code: str) -> None:
    with_account = build_record(SIMPLE_LINES, form=code)
    text = assert_text_layer(with_account, render_invoice_pdf(with_account))
    assert f"Forma płatności: {PAYMENT_NAMES[code]}" in text
    assert nrb_text(_NRB) in text
    if code != "6":  # a bank transfer needs an account
        without = build_record(SIMPLE_LINES, form=code, account=None)
        text = assert_text_layer(without, render_invoice_pdf(without))
        assert f"Forma płatności: {PAYMENT_NAMES[code]}" in text
        assert not re.search(r"\d{2} \d{4} \d{4}", text)
        assert "rachunku" not in text


def test_payment_names_cover_the_whole_enum() -> None:
    assert {form.value for form in PaymentForm} == set(PAYMENT_NAMES)


def test_exemption_basis_only_with_exempt_lines() -> None:
    plain = build_record(SIMPLE_LINES)
    assert "zwolnienia" not in norm(pdf_text(render_invoice_pdf(plain)))
    exempt = build_record([*SIMPLE_LINES, ("Szkolenie", "os.", "2", "450", "zw")])
    text = assert_text_layer(exempt, render_invoice_pdf(exempt))
    assert "Podstawa zwolnienia z VAT (zw): art. 43 ust. 1 pkt 37 ustawy o VAT" in text
    assert "zw 900,00 0,00 900,00" in text


def test_demo_footer_and_page_geometry(sample_records: list[InvoiceRecord]) -> None:
    pdf = render_invoice_pdf(sample_records[0])
    assert pdf.startswith(b"%PDF-")
    assert b"/Subtype /Image" not in pdf and b"/Subtype/Image" not in pdf
    document = pypdfium2.PdfDocument(pdf)
    try:
        assert len(document) == 1
        width, height = document[0].get_size()
    finally:
        document.close()
    assert (round(width), round(height)) == (595, 842)
    assert "Dokument wygenerowany na potrzeby demonstracji" in norm(pdf_text(pdf))


# -------------------------------------------------------------- layout robustness


def _longest(values: list[str]) -> str:
    return max(values, key=len)


@pytest.fixture(scope="module")
def maxima() -> dict[str, str]:
    from faker import Faker

    fake = Faker("pl_PL")
    fake.seed_instance(1)
    return {
        "last": _longest([fake.last_name() for _ in range(30000)]),
        "street": _longest([fake.street_address() for _ in range(5000)]),
        "city": _longest([fake.city() for _ in range(5000)]),
        "prefix": _longest([p for kind in SELLER_KINDS for p in kind.name_prefixes]),
        "legal": _longest([form for form, _ in LEGAL_FORMS if form]),
        "item": _longest([item.name for kind in SELLER_KINDS for item in kind.items]),
        "unit": _longest([item.unit for kind in SELLER_KINDS for item in kind.items]),
    }


def test_generator_maxima_are_what_the_worst_case_assumes(maxima: dict[str, str]) -> None:
    names = [r.seller.name for r in generate_invoice_records(count=1500)]
    worst = f"{maxima['prefix']} {maxima['last']} i {maxima['last']} {maxima['legal']}"
    assert len(worst) >= max(len(n) for n in names)
    items = [line.name for r in generate_invoice_records(count=300) for line in r.lines]
    assert max(map(len, items)) <= len(maxima["item"])


def _worst_case_record(maxima: dict[str, str], *, big_numbers: bool) -> InvoiceRecord:
    seller = f"{maxima['prefix']} {maxima['last']} i {maxima['last']} {maxima['legal']}"
    buyer = f"{maxima['prefix']} {maxima['last']}-{maxima['last']} i {maxima['last']} sp.k."
    qty, price = ("2000", "14000.00") if big_numbers else ("1", "1.00")
    lines: list[LineSpec] = [
        (maxima["item"], maxima["unit"], qty, price, rate)
        for rate in ("23", "8", "5", "zw", "23", "8")
    ]
    return build_record(
        lines,
        seller_name=seller,
        buyer_name=buyer,
        number="FS/2026/000140/ABCDEFGHIJKLMNOP",
        place=maxima["city"],
        seller_address=(maxima["street"], f"99-999 {maxima['city']}"),
    )


@pytest.mark.parametrize("big_numbers", [False, True])
def test_worst_case_generator_lengths_stay_on_one_page_unclipped(
    maxima: dict[str, str], big_numbers: bool
) -> None:
    record = _worst_case_record(maxima, big_numbers=big_numbers)
    assert len(record.lines) == 6
    pdf = render_invoice_pdf(record)
    assert_text_layer(record, pdf)  # also asserts exactly one page
    document = pypdfium2.PdfDocument(pdf)
    try:
        page = document[0]
        width, height = page.get_size()
        textpage = page.get_textpage()
        for index in range(textpage.count_chars()):
            if textpage.get_text_range(index, 1).isspace():
                continue
            left, bottom, right, top = textpage.get_charbox(index)
            assert left >= -0.5 and right <= width + 0.5, index
            assert bottom >= -0.5 and top <= height + 0.5, index
    finally:
        document.close()


def test_every_catalogue_item_name_renders_in_full() -> None:
    for kind in SELLER_KINDS:
        specs: list[LineSpec] = [(i.name, i.unit, "3", i.price_min, i.rate) for i in kind.items[:6]]
        record = build_record(specs, exemption_basis=kind.exemption_basis or "x")
        assert_text_layer(record, render_invoice_pdf(record))


def test_long_unbroken_word_in_an_item_name_is_not_lost() -> None:
    record = build_record([("X" * 70 + " koniec", "szt.", "1", "10", "23")])
    text = squash(pdf_text(render_invoice_pdf(record)))
    assert "X" * 70 in text and "koniec" in text


def test_extreme_amounts_render() -> None:
    record = build_record(
        [("Maszyna", "szt.", "70000", "9999.99", "23"), ("Usługa", "usł.", "1", "0.01", "zw")]
    )
    assert_text_layer(record, render_invoice_pdf(record))


def test_render_of_a_billion_or_more_is_a_documented_value_error() -> None:
    """Limit of `amount_in_words` (0 .. 999 999 999 PLN); the generator stays far below."""
    record = build_record([("Maszyna", "szt.", "1", "1000000000", "zw")])
    with pytest.raises(ValueError, match="out of range"):
        render_invoice_pdf(record)


# ----------------------------------------------------------------------- security

PAYLOADS = [
    '<script>alert("x")</script> & \'q\' "dq"',
    "&amp; &lt;b&gt; &#x41; &copy;",
    "{{ 7*7 }} {% if 1 %}x{% endif %} ${7*7}",
    '<img src="http://127.0.0.1:9/x.png"> end',
    "url(http://127.0.0.1:9/a.css) end",
    "<style>@import url(http://127.0.0.1:9/a.css);</style> end",
    '<link rel="stylesheet" href="http://127.0.0.1:9/a.css"> end',
    "</td></tr></table><h1>X</h1> end",
    "Spółka <b>A</b> & Syn",
]
FORBIDDEN_TAGS = {"script", "img", "link", "iframe", "object", "b"}


class _Tags(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: list[str] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        self.tags.append(tag)


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    attempts: list[str] = []

    def blocker(name: str) -> Any:
        def blocked(*args: Any, **kwargs: Any) -> Any:
            attempts.append(name)
            raise OSError("network access is forbidden in this test")

        return blocked

    for owner, name in (
        (socket.socket, "connect"),
        (socket.socket, "connect_ex"),
        (socket, "getaddrinfo"),
        (socket, "gethostbyname"),
        (socket, "create_connection"),
    ):
        monkeypatch.setattr(owner, name, blocker(name))
    yield attempts


def test_network_guard_works(no_network: list[str]) -> None:
    with pytest.raises(OSError, match="forbidden"):
        socket.create_connection(("127.0.0.1", 9))
    assert no_network


@pytest.mark.parametrize("payload", PAYLOADS)
def test_hostile_text_is_literal_in_the_text_layer_and_never_fetched(
    payload: str, no_network: list[str]
) -> None:
    record = build_record(
        [(payload, "szt.", "1", "10", "23"), ("Szkolenie", "os.", "1", "10", "zw")],
        seller_name=payload + " sp. z o.o.",
        buyer_name=payload,
        number=payload[:60],
        place=payload,
        seller_address=(payload, payload),
        exemption_basis=payload,
    )
    parser = _Tags()
    parser.feed(render_invoice_html(record))
    assert FORBIDDEN_TAGS.isdisjoint(parser.tags)
    assert parser.tags.count("h1") == 1
    assert parser.tags.count("style") == 1
    text = squash(pdf_text(render_invoice_pdf(record)))  # long values wrap anywhere
    assert squash(payload) in text
    assert squash(payload + " sp. z o.o.") in text
    assert squash(f"Podstawa zwolnienia z VAT (zw):{payload}") in text
    assert text.count(squash(payload)) >= 7  # every place the value was used
    assert no_network == []


@pytest.mark.parametrize(
    "markup",
    [
        '<link rel="stylesheet" href="http://127.0.0.1:9/a.css">',
        '<style>@import "http://127.0.0.1:9/a.css";</style>',
        "<style>body{background:url(http://127.0.0.1:9/a.png)}</style>",
        '<img src="file:///etc/passwd">',
        '<img src="//127.0.0.1:9/a.png">',
        '<body background="http://127.0.0.1:9/a.png">',
    ],
)
def test_raw_markup_cannot_trigger_a_fetch(markup: str, no_network: list[str]) -> None:
    try:
        _html_to_pdf(f"<html><head>{markup}</head><body><p>x</p>{markup}</body></html>")
    except ValueError as error:
        assert "refusing to fetch" in str(error)
    assert no_network == []


# --------------------------------------------------------------- determinism


_HASH_SCRIPT = (
    "import hashlib\n"
    "from digital_mailroom.tools.synth.records import generate_invoice_records\n"
    "from digital_mailroom.tools.synth.render_pdf import render_invoice_pdf\n"
    "for r in generate_invoice_records(count=4):\n"
    "    print(hashlib.sha256(render_invoice_pdf(r)).hexdigest())\n"
)


def _hashes_in_subprocess(hash_seed: str) -> list[str]:
    src = Path(digital_mailroom.__file__).resolve().parent.parent
    env = {**os.environ, "PYTHONHASHSEED": hash_seed, "PYTHONPATH": str(src)}
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", _HASH_SCRIPT],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=300,
    )
    return result.stdout.split()


@pytest.mark.slow
def test_pdf_bytes_do_not_depend_on_the_process_or_hash_seed() -> None:
    local = [
        hashlib.sha256(render_invoice_pdf(r)).hexdigest() for r in generate_invoice_records(count=4)
    ]
    assert len(set(local)) == 4
    for hash_seed in ("0", "1", "271828"):
        assert _hashes_in_subprocess(hash_seed) == local


def test_no_timestamps_or_document_id_in_the_pdf(sample_records: list[InvoiceRecord]) -> None:
    for record in sample_records[:6]:
        pdf = render_invoice_pdf(record)
        for marker in (rb"/CreationDate", rb"/ModDate", rb"CreateDate", rb"ModifyDate", rb"xmp:"):
            assert re.search(marker, pdf) is None, marker
        assert re.search(rb"/ID(?![A-Za-z0-9])", pdf) is None
        document = pypdfium2.PdfDocument(pdf)
        try:
            meta = document.get_metadata_dict()
        finally:
            document.close()
        assert not meta.get("CreationDate") and not meta.get("ModDate")


def test_pdf_bytes_do_not_depend_on_the_clock(sample_records: list[InvoiceRecord]) -> None:
    first = render_invoice_pdf(sample_records[0])
    time.sleep(1.1)
    assert render_invoice_pdf(sample_records[0]) == first


# ---------------------------------------------------------- layouts and purity


@pytest.mark.parametrize(
    "layout", ["fancy", "", "Basic", "basic ", "../templates/_base", "basic.css"]
)
def test_unknown_layout_is_a_value_error(layout: str) -> None:
    record = build_record(SIMPLE_LINES)
    with pytest.raises(ValueError, match="unknown PDF layout"):
        render_invoice_pdf(record, layout=layout)
    with pytest.raises(ValueError, match="unknown PDF layout"):
        render_invoice_html(record, layout=layout)


def test_error_message_lists_the_valid_layouts() -> None:
    with pytest.raises(ValueError) as info:
        render_invoice_pdf(build_record(SIMPLE_LINES), layout="nope")
    assert all(layout in str(info.value) for layout in PDF_LAYOUTS)


def test_every_layout_renders_the_same_values(sample_records: list[InvoiceRecord]) -> None:
    for layout in PDF_LAYOUTS:
        record = sample_records[3]
        assert_text_layer(record, render_invoice_pdf(record, layout), layout=layout)


def test_rendering_does_not_mutate_the_record(sample_records: list[InvoiceRecord]) -> None:
    for record in (sample_records[0], build_record(SIMPLE_LINES, form="1", account=None)):
        before = record.model_dump()
        lines_before = record.lines
        render_invoice_html(record)
        render_invoice_pdf(record)
        assert record.model_dump() == before
        assert record.lines is lines_before
