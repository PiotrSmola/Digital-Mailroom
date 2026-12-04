"""Final-pass gap tests for the PDF text layer: hyphenated and slashed values at line ends,
overlong tokens, dashes for None, raw stylesheets."""

import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pypdfium2
import pytest

from digital_mailroom.domain.rules.bank_account import format_nrb
from digital_mailroom.tools.synth import render_pdf
from digital_mailroom.tools.synth.records import (
    Invoice,
    InvoiceRecord,
    generate_invoice_records,
    record_to_json,
)
from digital_mailroom.tools.synth.render_pdf import (
    MISSING_VALUE,
    WORD_JOINER,
    render_invoice_html,
    render_invoice_pdf,
    stylesheet,
)

TEMPLATES_DIR = Path(render_pdf.__file__).parent / "templates"
MM = 72 / 25.4

# Faker-style double-barrelled surnames and cities, the catalogue's awkward words, long
# slashed numbers, a dash inside a word.
VALUES = [
    "Kowalska-Nowakowska",
    "Jabłońska-Wiśniewska",
    "Bielsko-Biała",
    "Kędzierzyn-Koźle",
    "Czechowice-Dziedzice",
    "e-learningowej",
    "Roll-up",
    "USB-C",
    "g/m²",
    "98/04",
    "FV/ODDZIAL-KRAKOW/2026/11/000140",
    "FV/2026/11/12/KOR-3/A",
    "a–b",  # noqa: RUF001  (en dash inside a word)
    "a—b",
]
# Filler words of different widths move the value to different positions in the line.
FILLERS = ["ab", "Lorem", "Przedsiębiorstwo"]


@pytest.fixture(scope="module")
def base() -> InvoiceRecord:
    return generate_invoice_records(count=3)[1]


def _invoice(base: InvoiceRecord, **changes: Any) -> Invoice:
    data = record_to_json(base)
    del data["defects"]
    for key, value in changes.items():
        data[key] = {**data[key], **value} if isinstance(value, dict) else value
    return Invoice.model_validate(data)


def _pages(pdf: bytes) -> list[str]:
    document = pypdfium2.PdfDocument(pdf)
    try:
        return [page.get_textpage().get_text_range() for page in document]
    finally:
        document.close()


def _flat(pdf: bytes) -> str:
    return " ".join(" ".join(_pages(pdf)).split())


def _line_end_variants(value: str, filler: str, start: int) -> dict[str, str]:
    """Fields in which `value` follows a run of `start` filler words."""
    return {
        "name": f"{(filler + ' ') * start}{value} koniec",
        "tail": f"{(filler + ' ') * start}{value}",
    }


@pytest.mark.parametrize("filler", FILLERS)
@pytest.mark.parametrize("value", VALUES)
@pytest.mark.slow
def test_value_is_exact_in_the_text_layer_wherever_the_line_ends(
    base: InvoiceRecord, value: str, filler: str
) -> None:
    room = (250 - len(value) - 8) // (len(filler) + 1)  # Text256 limit of the fields
    for start in range(0, min(48, room - 3), 12):
        names = [_line_end_variants(value, filler, start + k)["name"] for k in range(3)]
        tail = _line_end_variants(value, filler, start)["tail"]
        data_line = record_to_json(base)["lines"][0]
        invoice = _invoice(
            base,
            lines=[{**data_line, "position": i, "name": n} for i, n in enumerate(names, 1)],
            place_of_issue=tail,
            buyer={"name": tail, "address_line1": tail},
            seller={"address_line2": tail},
            exemption_basis=tail,
        )
        text = _flat(render_invoice_pdf(invoice))
        assert "￾" not in text, (value, start)
        assert WORD_JOINER not in text, (value, start)
        for expected in (*names, tail):
            assert expected in text, (value, filler, start, expected)


@pytest.mark.parametrize("value", VALUES)
@pytest.mark.slow
def test_invoice_number_value_is_exact_at_every_prefix_length(
    base: InvoiceRecord, value: str
) -> None:
    for pad in range(0, max(1, 46 - len(value)), 2):
        number = "X" * pad + (" " if pad % 2 else "") + value
        (page,) = _pages(render_invoice_pdf(_invoice(base, number=number)))
        assert number in page  # raw text: one line, no break or joiner inside
        assert "￾" not in page
        assert WORD_JOINER not in page


@pytest.mark.slow
def test_text_extraction_never_holds_the_joiner_for_generated_records() -> None:
    for record in generate_invoice_records(seed=7, count=25):
        pdf = render_invoice_pdf(record)
        text = " ".join(_pages(pdf))
        assert WORD_JOINER not in text
        assert "￾" not in text
        assert record.number in " ".join(text.split())


# ------------------------------------------------------------- overlong tokens


def _assert_inside_page_box(pdf: bytes) -> int:
    document = pypdfium2.PdfDocument(pdf)
    try:
        for page in document:
            width, height = page.get_size()
            textpage = page.get_textpage()
            for index in range(textpage.count_chars()):
                if textpage.get_text_range(index, 1).isspace():
                    continue
                left, bottom, right, top = textpage.get_charbox(index)
                assert left >= -0.5 and right <= width + 0.5, (index, left, right, width)
                assert bottom >= -0.5 and top <= height + 0.5, (index, bottom, top, height)
        return len(document)
    finally:
        document.close()


@pytest.mark.parametrize(
    "token",
    [
        "x" * 250,
        "ab-" * 80,
        "ab/" * 80,
        "Kowalska-Nowakowska" * 12,
        "—".join(["Segment"] * 30),
    ],
    ids=["plain", "hyphen", "slash", "surnames", "emdash"],
)
@pytest.mark.slow
def test_overlong_token_stays_inside_the_page_box(base: InvoiceRecord, token: str) -> None:
    data_line = record_to_json(base)["lines"][0]
    invoice = _invoice(
        base,
        number=token[:60],
        place_of_issue=token,
        seller={"name": token, "address_line1": token, "address_line2": token},
        buyer={"name": token, "address_line1": token},
        lines=[{**data_line, "name": token, "unit": token[:30]}],
        exemption_basis=token,
    )
    pdf = render_invoice_pdf(invoice)
    pages = _assert_inside_page_box(pdf)
    assert 1 <= pages <= 3
    squashed = "".join(_flat(pdf).replace("￾", "-").split())
    assert squashed.count(token) >= 3  # the content is wrapped, not dropped


# ------------------------------------------------------------ None and the dash


def test_default_output_has_no_dash_and_no_none(base: InvoiceRecord) -> None:
    html = render_invoice_html(base)
    text = _flat(render_invoice_pdf(base))
    assert MISSING_VALUE not in html
    assert MISSING_VALUE not in text
    assert "None" not in html
    assert "None" not in text


def test_omitted_optionals_leave_no_row_and_no_dash(base: InvoiceRecord) -> None:
    invoice = _invoice(base, exemption_basis=None, payment={"form": "1", "bank_account": None})
    html = render_invoice_html(invoice)
    text = _flat(render_invoice_pdf(invoice))
    for output in (html, text):
        assert "None" not in output
        assert MISSING_VALUE not in output
        assert "Numer rachunku" not in output
        assert "Podstawa zwolnienia" not in output


def test_a_none_that_reaches_the_output_is_a_dash_in_html_and_text_layer(
    base: InvoiceRecord,
) -> None:
    broken = base.model_copy(update={"currency": None})  # model_copy skips validation
    html = render_invoice_html(broken)
    assert f"{MISSING_VALUE}</span>" in html
    assert "None" not in html
    text = _flat(render_invoice_pdf(broken))
    assert MISSING_VALUE in text
    assert "None" not in text


def test_a_none_country_code_prints_a_dash_not_none(base: InvoiceRecord) -> None:
    broken = base.model_copy(
        update={"seller": base.seller.model_copy(update={"country_code": None})}
    )
    text = _flat(render_invoice_pdf(broken))
    assert MISSING_VALUE in text
    assert "None" not in text


def _with_none(record: InvoiceRecord, path: str) -> InvoiceRecord:
    """`record` with the value at `path` ("number", "seller.name", "lines.0.name") set to
    None, bypassing validation (`model_copy`) as a broken input would."""
    head, _, rest = path.partition(".")
    if not rest:
        return record.model_copy(update={head: None})
    part = getattr(record, head)
    if isinstance(part, tuple):
        index, _, field = rest.partition(".")
        items = list(part)
        items[int(index)] = items[int(index)].model_copy(update={field: None})
        return record.model_copy(update={head: tuple(items)})
    return record.model_copy(update={head: part.model_copy(update={rest: None})})


# One field per text filter: `nobreak`, `party_name`, `text` (party and line).
@pytest.mark.parametrize("path", ["number", "seller.name", "buyer.address_line1", "lines.0.name"])
def test_a_none_in_a_text_field_prints_a_dash(base: InvoiceRecord, path: str) -> None:
    broken = _with_none(base, path)
    html = render_invoice_html(broken)
    assert "None" not in html
    text = _flat(render_invoice_pdf(broken))
    assert MISSING_VALUE in text
    assert "None" not in text


def test_every_filter_takes_none() -> None:
    env = render_pdf._environment()
    names = ["text", "nobreak", "party_name", "amount", "quantity", "date_pl", "nip", "nrb"]
    names += ["rate", "rate_gross", "payment_form", "amount_words"]
    for name in names:
        output = env.from_string("{{ value | " + name + " }}").render(value=None)
        assert output == MISSING_VALUE, name
    assert render_pdf.keep_words(None) == MISSING_VALUE
    assert render_pdf.keep_together(None) == MISSING_VALUE
    assert render_pdf.party_name(None) == MISSING_VALUE


# ------------------------------------------------- optional fields, paid invoices


def _rendered(invoice: Invoice) -> tuple[str, str]:
    html = render_invoice_html(invoice)
    text = _flat(render_invoice_pdf(invoice))
    assert "None" not in html
    assert "None" not in text
    return html, text


NO_PAYMENT = {"due_date": None, "form": None, "bank_account": None}


def test_no_place_of_issue_leaves_its_row_out(base: InvoiceRecord) -> None:
    html, text = _rendered(_invoice(base, place_of_issue=None))
    for output in (html, text):
        assert "Miejsce wystawienia" not in output
        assert MISSING_VALUE not in output
        assert "Data wystawienia" in output


def test_lines_without_unit_quantity_and_price_print_dashes(base: InvoiceRecord) -> None:
    lines = [
        {**line, "unit": None, "quantity": None, "unit_net_price": None}
        for line in record_to_json(base)["lines"]
    ]
    html, text = _rendered(_invoice(base, lines=lines))
    count = len(lines)
    assert html.count(f'<td class="col-unit text">{MISSING_VALUE}</td>') == count
    assert html.count(f'<td class="col-qty num">{MISSING_VALUE}</td>') == count
    assert html.count(f'<td class="col-price num">{MISSING_VALUE}</td>') == count
    assert text.count(MISSING_VALUE) == 3 * count
    for line in base.lines:
        assert render_pdf.format_amount(line.net_value) in text


def test_paid_invoice_shows_the_payment_date_and_nothing_due(base: InvoiceRecord) -> None:
    payment = {"paid": True, "payment_date": "2026-11-20"}
    html, text = _rendered(_invoice(base, payment=payment))
    gross = render_pdf.format_amount(base.total_gross)
    for output in (html, text):
        assert "Termin płatności" not in output
        assert "Razem do zapłaty" not in output
        assert MISSING_VALUE not in output
        assert "Forma płatności" in output
    assert "<th>Zapłacono:</th><td" in html
    assert "Zapłacono: 20.11.2026" in text
    # "Słownie" spells the gross, so it directly follows "Razem brutto"; nothing is due.
    words = render_pdf.amount_in_words(base.total_gross)
    assert f"Razem brutto: {gross} PLN Słownie: {words} Do zapłaty: 0,00 PLN" in text
    assert text.count("Słownie:") == 1
    assert html.index("Razem brutto:") < html.index("Słownie:") < html.index("Do zapłaty:")


def test_unpaid_invoice_spells_the_amount_due_right_after_it(base: InvoiceRecord) -> None:
    html, text = _rendered(base)
    gross = render_pdf.format_amount(base.total_gross)
    words = render_pdf.amount_in_words(base.total_gross)
    assert f"Razem do zapłaty: {gross} PLN Słownie: {words}" in text
    assert text.count("Słownie:") == 1
    for output in (html, text):
        assert "Razem brutto" not in output
        assert "Do zapłaty: 0,00" not in output


def test_invoice_without_payment_details_has_no_payment_block(base: InvoiceRecord) -> None:
    # Like official sample 26: no payment block and one-line addresses.
    seller_address = "Akacjowa 1, 00-001 Warszawa"
    buyer_address = "Hauptstraße 1, 10115 Berlin"
    invoice = _invoice(
        base,
        payment=NO_PAYMENT,
        seller={"address_line1": seller_address, "address_line2": None},
        buyer={"address_line1": buyer_address, "address_line2": None, "country_code": "DE"},
    )
    html, text = _rendered(invoice)
    assert 'class="payment"' not in html
    for output in (html, text):
        for label in ("Forma płatności", "Termin płatności", "Numer rachunku", "Zapłacono"):
            assert label not in output
        assert MISSING_VALUE not in output
        assert "Razem do zapłaty" in output
    assert seller_address in text
    assert f"{buyer_address} DE" in text


@pytest.mark.parametrize(
    ("payment", "absent", "present"),
    [
        ({"form": None}, "Forma płatności", "Termin płatności"),
        ({"due_date": None}, "Termin płatności", "Forma płatności"),
    ],
)
def test_each_missing_payment_detail_leaves_only_its_row_out(
    base: InvoiceRecord, payment: dict[str, Any], absent: str, present: str
) -> None:
    html, text = _rendered(_invoice(base, payment=payment))
    for output in (html, text):
        assert absent not in output
        assert present in output
        assert MISSING_VALUE not in output


def test_amount_in_words_never_breaks_after_the_slash(base: InvoiceRecord) -> None:
    html = render_invoice_html(base)
    words = render_pdf.amount_in_words(base.total_gross)
    zloty, _, grosze = words.rpartition(" ")
    assert grosze.endswith("/100")
    joined = grosze.replace("/", f"{WORD_JOINER}/{WORD_JOINER}")
    assert f'Słownie: <span class="text">{zloty} {joined}</span>' in html
    assert words in _flat(render_invoice_pdf(base))


# ----------------------------------------------------------------- stylesheets


@pytest.fixture
def template_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A copy of the templates directory that the renderer uses for one test."""
    target = tmp_path / "templates"
    shutil.copytree(TEMPLATES_DIR, target, ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.setattr(render_pdf, "_TEMPLATES_DIR", target)
    render_pdf._environment.cache_clear()
    stylesheet.cache_clear()
    yield target
    monkeypatch.undo()
    render_pdf._environment.cache_clear()
    stylesheet.cache_clear()


def test_css_with_jinja_syntax_survives_into_html_and_pdf(
    template_copy: Path, base: InvoiceRecord
) -> None:
    marker = "/* {# open {{ boom }} {% block x %} #} */\n.marker { content: '{{'; }\n"
    css_file = template_copy / "basic.css"
    css_file.write_text(css_file.read_text(encoding="utf-8") + marker, encoding="utf-8")
    html = render_invoice_html(base)
    assert marker in html
    (page, *rest) = _pages(render_invoice_pdf(base))
    assert not rest
    assert base.number in page


@pytest.mark.parametrize(
    "name",
    [
        "",
        "basic",
        "basic.css.bak",
        "basic.CSS",
        "_base.html.j2",
        "invoice_basic.html.j2",
        "../render_pdf.py",
        "../templates/basic.css",
        "sub/../basic.css",
        "..\\basic.css",
        "/etc/passwd",
        "/etc/hosts.css",
        "nonexistent.css",
        ".",
        "..",
    ],
)
def test_stylesheet_refuses_non_css_and_paths_outside_the_directory(name: str) -> None:
    with pytest.raises(ValueError, match="stylesheet"):
        stylesheet(name)


def test_stylesheet_refuses_a_css_file_with_a_closing_tag(template_copy: Path) -> None:
    (template_copy / "evil.css").write_text("a{} </style><script>x</script>", encoding="utf-8")
    with pytest.raises(ValueError, match="</"):
        stylesheet("evil.css")


def test_stylesheet_refuses_a_directory_named_like_css(template_copy: Path) -> None:
    (template_copy / "dir.css").mkdir()
    with pytest.raises(ValueError, match="stylesheet"):
        stylesheet("dir.css")


def test_stylesheet_returns_the_file_byte_for_byte(template_copy: Path) -> None:
    css = "a { content: 'ąś {{ x }}'; }\n\n"
    (template_copy / "x.css").write_bytes(css.encode("utf-8"))
    assert stylesheet("x.css") == css


# ------------------------------------------------ the never-seen layout "itemized"

# Wording of the shared `_invoice.html.j2` blocks that `itemized` must not reuse.
SHARED_WORDING = (
    "Razem do zapłaty",
    "Forma płatności",
    "Termin płatności",
    "Numer rachunku",
    "Podstawa zwolnienia",
    "Osoba upoważniona",
    "Razem brutto",
)


def _itemized(invoice: Invoice) -> tuple[str, str]:
    html = render_invoice_html(invoice, "itemized")
    text = _flat(render_invoice_pdf(invoice, "itemized"))
    assert "None" not in html
    assert "None" not in text
    return html, text


def test_itemized_shares_no_invoice_block_with_the_development_layouts(
    base: InvoiceRecord,
) -> None:
    template = (TEMPLATES_DIR / "invoice_itemized.html.j2").read_text(encoding="utf-8")
    # Only the page skeleton: no shared invoice macros, no other layout to extend.
    assert '{% extends "_base.html.j2" %}' in template
    assert [tag for tag in ("{% import", "{% from", "{% include") if tag in template] == []
    paid = _invoice(base, payment={"paid": True, "payment_date": "2026-11-20"})
    for invoice in (_invoice(base), paid):
        html, text = _itemized(invoice)
        for output in (html, text):
            assert [label for label in SHARED_WORDING if label in output] == []


def test_itemized_states_the_terms_and_the_amount_due_in_its_own_words(
    base: InvoiceRecord,
) -> None:
    _, text = _itemized(_invoice(base))
    gross = render_pdf.format_amount(base.total_gross)
    words = render_pdf.amount_in_words(base.total_gross)
    due = base.payment.due_date.strftime("%d.%m.%Y")
    assert f"Kwota do zapłaty: {gross} PLN Kwota słownie: {words}" in text
    assert f"Sposób zapłaty: przelew; termin zapłaty {due}" in text
    assert base.payment.bank_account is not None
    assert f"Nr konta: {format_nrb(base.payment.bank_account)}" in text
    assert "Wystawił(a) Odebrał(a)" in text


def test_itemized_paid_invoice_shows_the_payment_date_and_nothing_left(
    base: InvoiceRecord,
) -> None:
    _, text = _itemized(_invoice(base, payment={"paid": True, "payment_date": "2026-11-20"}))
    gross = render_pdf.format_amount(base.total_gross)
    assert "Sposób zapłaty: przelew; zapłacono dnia 20.11.2026" in text
    assert f"Wartość brutto: {gross} PLN Kwota słownie:" in text
    assert "Pozostało do zapłaty: 0,00 PLN" in text
    assert "Kwota do zapłaty" not in text and "termin zapłaty" not in text


def test_itemized_leaves_out_what_the_invoice_does_not_state(base: InvoiceRecord) -> None:
    html, text = _itemized(_invoice(base, payment=NO_PAYMENT, exemption_basis=None))
    for output in (html, text):
        assert "Warunki płatności" not in output
        assert "Nr konta" not in output
        assert "zwolniona z VAT" not in output
        assert MISSING_VALUE not in output
    _, text = _itemized(_invoice(base, payment={"form": None, "bank_account": None}))
    assert f"termin zapłaty {base.payment.due_date.strftime('%d.%m.%Y')}" in text
    assert "Sposób zapłaty" not in text and "Nr konta" not in text
