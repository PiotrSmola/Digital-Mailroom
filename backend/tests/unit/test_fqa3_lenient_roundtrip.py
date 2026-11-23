"""Fix-batch QA 3: lenient `Invoice` against the renderers.

Every optional field of the lenient `Invoice` is absent or present, paid or unpaid. The
KSeF renderer must give schema-valid FA(3) with exactly the elements that are present, the
PDF renderer must never print "None", must print the documented dash and leave out the
documented rows, and the consistency rules must report nothing for an internally
consistent invoice (the one documented exception: an unpaid transfer without an account).
"""

import itertools
from datetime import date
from decimal import Decimal
from typing import Any, Final

import pypdfium2
import pytest

from digital_mailroom.domain.rules.consistency import (
    ConsistencyCheck,
    ProblemKind,
    consistency_problems,
)
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.extraction.ksef import FA3_NAMESPACE, parse_fa3
from digital_mailroom.tools.synth.ksef_xml import render_ksef_xml
from digital_mailroom.tools.synth.render_pdf import MISSING_VALUE, render_invoice_pdf

NS = {"fa": FA3_NAMESPACE}
PAID_ON: Final = "2026-11-20"
ZERO: Final = Decimal(0)

# The optional facts of a lenient invoice; each is on (present) or off (absent).
FACTORS: Final = (
    "place",
    "seller_line2",
    "buyer_line2",
    "unit",
    "quantity",
    "price",
    "due",
    "form",
    "account",
    "paid",
)


def _base() -> dict[str, Any]:
    """A complete, consistent invoice: 2 lines (23 % and 8 %), unpaid transfer."""
    return {
        "number": "FV/1/11/2026",
        "issue_date": "2026-11-10",
        "sale_date": "2026-11-10",
        "place_of_issue": "Kraków",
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
                "name": "Usługa serwisowa",
                "unit": "usł.",
                "quantity": "2",
                "unit_net_price": "100.00",
                "net_value": "200.00",
                "vat_rate": "23",
            },
            {
                "position": 2,
                "name": "Materiały",
                "unit": "szt.",
                "quantity": "1",
                "unit_net_price": "50.00",
                "net_value": "50.00",
                "vat_rate": "8",
            },
        ],
        "rate_totals": [
            {"rate": "23", "net": "200.00", "vat": "46.00"},
            {"rate": "8", "net": "50.00", "vat": "4.00"},
        ],
        "total_net": "250.00",
        "total_vat": "50.00",
        "total_gross": "300.00",
        "payment": {
            "due_date": "2026-11-24",
            "form": "6",
            "bank_account": "65098128657135216173113632",
            "paid": False,
            "payment_date": None,
        },
        "exemption_basis": None,
    }


def build(present: frozenset[str]) -> Invoice:
    """The base invoice with every factor outside `present` absent."""
    data = _base()
    if "place" not in present:
        data["place_of_issue"] = None
    if "seller_line2" not in present:
        data["seller"]["address_line2"] = None
    if "buyer_line2" not in present:
        data["buyer"]["address_line2"] = None
    for line in data["lines"]:
        for key, factor in (
            ("unit", "unit"),
            ("quantity", "quantity"),
            ("unit_net_price", "price"),
        ):
            if factor not in present:
                line[key] = None
    pay = data["payment"]
    if "due" not in present:
        pay["due_date"] = None
    if "form" not in present:
        pay["form"] = None
    if "account" not in present:
        pay["bank_account"] = None
    if "paid" in present:
        pay["paid"] = True
        pay["payment_date"] = PAID_ON
    return Invoice.model_validate(data)


def pairwise(factors: tuple[str, ...]) -> list[frozenset[str]]:
    """A small deterministic set of cases in which every pair of values of every pair of
    factors occurs (greedy covering array)."""
    uncovered = {
        (i, a, j, b)
        for i, j in itertools.combinations(range(len(factors)), 2)
        for a in (False, True)
        for b in (False, True)
    }
    cases: list[tuple[bool, ...]] = []
    all_rows = list(itertools.product((False, True), repeat=len(factors)))
    while uncovered:
        best = max(
            all_rows,
            key=lambda row: sum((i, row[i], j, row[j]) in uncovered for i, j in _PAIRS),
        )
        cases.append(best)
        uncovered -= {(i, best[i], j, best[j]) for i, j in _PAIRS}
    return [frozenset(f for f, on in zip(factors, row, strict=True) if on) for row in cases]


_PAIRS: Final = list(itertools.combinations(range(len(FACTORS)), 2))
PAIRWISE: Final = pairwise(FACTORS)
ALL_CASES: Final = [
    frozenset(f for f, on in zip(FACTORS, row, strict=True) if on)
    for row in itertools.product((False, True), repeat=len(FACTORS))
]


def _id(present: frozenset[str]) -> str:
    return "+".join(f for f in FACTORS if f in present) or "none"


def _pdf_text(pdf: bytes) -> str:
    document = pypdfium2.PdfDocument(pdf)
    try:
        return " ".join(" ".join(page.get_textpage().get_text_range() for page in document).split())
    finally:
        document.close()


def _expected_problems(present: frozenset[str]) -> list[tuple[str, str, str]]:
    # An unpaid transfer without an account is the one documented problem of a consistent
    # invoice (its absent due date, form, place or lines never are).
    if "paid" not in present and "form" in present and "account" not in present:
        return [(ConsistencyCheck.BANK_ACCOUNT, ProblemKind.MISSING, "payment.bank_account")]
    return []


def test_pairwise_set_is_small_and_covers_every_pair() -> None:
    assert 4 <= len(PAIRWISE) <= 16
    assert len(set(PAIRWISE)) == len(PAIRWISE)
    assert len(ALL_CASES) == 2 ** len(FACTORS)


# ------------------------------------------------------------------------ KSeF


@pytest.mark.parametrize("present", ALL_CASES, ids=_id)
def test_ksef_is_valid_and_has_exactly_the_present_elements(present: frozenset[str]) -> None:
    invoice = build(present)
    xml = render_ksef_xml(invoice)  # validates against the XSD itself
    root, problems = parse_fa3(xml)
    assert problems == []
    assert root is not None

    def has(path: str) -> bool:
        return bool(root.xpath(path, namespaces=NS))

    assert has("fa:Fa/fa:P_1M") == ("place" in present)
    assert has("fa:Podmiot1/fa:Adres/fa:AdresL2") == ("seller_line2" in present)
    assert has("fa:Podmiot2/fa:Adres/fa:AdresL2") == ("buyer_line2" in present)
    rows = root.xpath("fa:Fa/fa:FaWiersz", namespaces=NS)
    assert len(rows) == 2
    for row in rows:
        for tag, factor in (("P_8A", "unit"), ("P_8B", "quantity"), ("P_9A", "price")):
            assert bool(row.xpath(f"fa:{tag}", namespaces=NS)) == (factor in present)
        assert row.xpath("fa:P_11", namespaces=NS)
    paid = "paid" in present
    assert has("fa:Fa/fa:Platnosc/fa:Zaplacono") == paid
    assert has("fa:Fa/fa:Platnosc/fa:DataZaplaty") == paid
    assert has("fa:Fa/fa:Platnosc/fa:TerminPlatnosci/fa:Termin") == ("due" in present)
    assert has("fa:Fa/fa:Platnosc/fa:FormaPlatnosci") == ("form" in present)
    assert has("fa:Fa/fa:Platnosc/fa:RachunekBankowy/fa:NrRB") == ("account" in present)
    # No Platnosc block at all without a detail (an element is never written empty).
    assert has("fa:Fa/fa:Platnosc") == bool(present & {"paid", "due", "form", "account"})
    # No element is ever empty.
    assert all(
        (e.text or "").strip() or len(e)
        for e in root.iter()
        if isinstance(e.tag, str) and e.tag != f"{{{FA3_NAMESPACE}}}Faktura"
    )
    if paid:
        assert root.xpath("string(fa:Fa/fa:Platnosc/fa:DataZaplaty)", namespaces=NS) == PAID_ON


@pytest.mark.parametrize("present", PAIRWISE, ids=_id)
def test_ksef_is_byte_deterministic_for_lenient_invoices(present: frozenset[str]) -> None:
    assert render_ksef_xml(build(present)) == render_ksef_xml(build(present))


# ------------------------------------------------------------------- consistency


@pytest.mark.parametrize("present", ALL_CASES, ids=_id)
def test_a_consistent_lenient_invoice_has_no_problems(present: frozenset[str]) -> None:
    invoice = build(present)
    for problems in (consistency_problems(invoice), consistency_problems(invoice, tolerance=ZERO)):
        found = [(p.code, p.kind, p.field) for p in problems]
        assert found == _expected_problems(present)


# ------------------------------------------------------------------------- PDF


@pytest.mark.parametrize("present", PAIRWISE, ids=_id)
def test_pdf_shows_what_is_present_and_omits_what_is_documented(present: frozenset[str]) -> None:
    text = _pdf_text(render_invoice_pdf(build(present)))
    assert "None" not in text
    assert ("Miejsce wystawienia" in text) == ("place" in present)
    assert ("Kraków" in text) == ("place" in present)
    assert ("17-340 Żywiec" in text) == ("seller_line2" in present)
    assert ("90-361 Łódź" in text) == ("buyer_line2" in present)
    # The dash stands in for an absent unit, quantity or price cell, and only for those.
    line_cells_absent = not {"unit", "quantity", "price"} <= present
    assert (MISSING_VALUE in text) == line_cells_absent
    if "unit" in present:
        assert "usł." in text
    paid = "paid" in present
    assert ("Forma płatności" in text) == ("form" in present)
    assert ("Numer rachunku" in text) == ("account" in present)
    assert ("Zapłacono" in text) == paid
    if paid:
        assert "20.11.2026" in text
        assert "Termin płatności" not in text  # the payment date replaces the due date
        assert "Razem brutto" in text
        assert "Do zapłaty: 0,00 PLN" in text
        assert "Razem do zapłaty" not in text
    else:
        assert ("Termin płatności" in text) == ("due" in present)
        assert ("24.11.2026" in text) == ("due" in present)
        assert "Razem do zapłaty" in text
        assert "Do zapłaty: 0,00" not in text
    # The amount in words spells the gross in both cases.
    assert "trzysta złotych 00/100" in text
    # A payment table needs a detail; none -> none of its row labels.
    if not present & {"paid", "due", "form", "account"}:
        for label in ("Forma płatności", "Termin płatności", "Numer rachunku", "Zapłacono"):
            assert label not in text


def test_pdf_baseline_has_no_dash_of_its_own() -> None:
    """The dash assertions above rely on a complete invoice printing no U+2014."""
    assert MISSING_VALUE not in _pdf_text(render_invoice_pdf(build(frozenset(FACTORS) - {"paid"})))


def test_pdf_with_every_optional_field_absent_still_renders() -> None:
    text = _pdf_text(render_invoice_pdf(build(frozenset())))
    assert "Faktura VAT" in text
    assert "FV/1/11/2026" in text
    assert "None" not in text
    assert date(2026, 11, 10).strftime("%d.%m.%Y") in text
