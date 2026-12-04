from decimal import Decimal
from pathlib import Path
from typing import Any

import pypdfium2
import pytest

from digital_mailroom.domain.rules.bank_account import format_nrb
from digital_mailroom.domain.rules.nip import format_nip
from digital_mailroom.tools.synth import render_pdf
from digital_mailroom.tools.synth.records import (
    Invoice,
    InvoiceRecord,
    VatRate,
    generate_invoice_records,
    record_to_json,
)
from digital_mailroom.tools.synth.render_pdf import (
    PDF_LAYOUTS,
    WORD_JOINER,
    _html_to_pdf,
    amount_in_words,
    format_amount,
    format_quantity,
    format_rate,
    keep_together,
    keep_words,
    render_invoice_html,
    render_invoice_pdf,
    stylesheet,
)

TEMPLATES_DIR = Path(render_pdf.__file__).parent / "templates"


def _pdf_pages_text(pdf: bytes) -> list[str]:
    document = pypdfium2.PdfDocument(pdf)
    try:
        return [page.get_textpage().get_text_range() for page in document]
    finally:
        document.close()


@pytest.fixture(scope="module")
def records() -> list[InvoiceRecord]:
    return generate_invoice_records(count=200)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("0.00", "0,00"),
        ("7.5", "7,50"),
        ("999.99", "999,99"),
        ("1234.50", "1 234,50"),
        ("1234567.00", "1 234 567,00"),
        ("0.125", "0,125"),
        ("-1500.00", "-1 500,00"),
    ],
)
def test_format_amount(value: str, expected: str) -> None:
    assert format_amount(Decimal(value)) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [("3", "3"), ("3.00", "3"), ("2.50", "2,5"), ("1500", "1 500"), ("0.125", "0,125")],
)
def test_format_quantity(value: str, expected: str) -> None:
    assert format_quantity(Decimal(value)) == expected


def test_format_rate_is_derived_from_the_rate() -> None:
    assert format_rate(VatRate.RATE_23) == "23%"
    assert format_rate(VatRate.EXEMPT) == "zw"
    for rate in VatRate:
        expected = rate.value if rate.percent is None else f"{rate.percent.normalize():f}%"
        assert format_rate(rate) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("0.00", "zero złotych 00/100"),
        ("1.01", "jeden złoty 01/100"),
        ("2.00", "dwa złote 00/100"),
        ("5.00", "pięć złotych 00/100"),
        ("12.00", "dwanaście złotych 00/100"),
        ("22.40", "dwadzieścia dwa złote 40/100"),
        ("112.00", "sto dwanaście złotych 00/100"),
        ("1000.00", "tysiąc złotych 00/100"),
        ("1234.50", "tysiąc dwieście trzydzieści cztery złote 50/100"),
        ("2000.00", "dwa tysiące złotych 00/100"),
        ("12345.67", "dwanaście tysięcy trzysta czterdzieści pięć złotych 67/100"),
        ("22000.00", "dwadzieścia dwa tysiące złotych 00/100"),
        ("101000.00", "sto jeden tysięcy złotych 00/100"),
        ("1000000.00", "milion złotych 00/100"),
        ("2512014.99", "dwa miliony pięćset dwanaście tysięcy czternaście złotych 99/100"),
    ],
)
def test_amount_in_words(value: str, expected: str) -> None:
    assert amount_in_words(Decimal(value)) == expected


def test_unknown_layout_is_rejected(records: list[InvoiceRecord]) -> None:
    with pytest.raises(ValueError, match="basic"):
        render_invoice_pdf(records[0], layout="fancy")


def test_output_is_deterministic_and_the_record_is_untouched(
    records: list[InvoiceRecord],
) -> None:
    record = records[0]
    before = record_to_json(record)
    assert render_invoice_pdf(record) == render_invoice_pdf(record)
    assert record_to_json(record) == before


def test_one_page_with_the_record_values_in_the_text_layer(
    records: list[InvoiceRecord],
) -> None:
    longest = max(records, key=lambda r: (len(r.lines), sum(len(line.name) for line in r.lines)))
    exempt = next(r for r in records if r.exemption_basis is not None)
    assert len(longest.lines) == 6
    for record in (longest, exempt):
        for layout in PDF_LAYOUTS:
            pages = _pdf_pages_text(render_invoice_pdf(record, layout))
            assert len(pages) == 1
            text = " ".join(pages[0].split())
            # The never-seen layout words the amount due its own way.
            due_label = "Kwota do zapłaty" if layout == "itemized" else "Razem do zapłaty"
            expected = [
                f"Faktura VAT nr {record.number}",
                format_nip(record.seller.nip),
                format_nip(record.buyer.nip),
                record.issue_date.strftime("%d.%m.%Y"),
                record.sale_date.strftime("%d.%m.%Y"),
                record.payment.due_date.strftime("%d.%m.%Y"),
                f"{due_label}: {format_amount(record.total_gross)} PLN",
                "przelew",
                *(line.name for line in record.lines),
            ]
            if record.payment.bank_account is not None:
                expected.append(format_nrb(record.payment.bank_account))
            if record.exemption_basis is not None:
                expected += ["zw", record.exemption_basis]
            assert [value for value in expected if value not in text] == []


def test_record_text_is_escaped(records: list[InvoiceRecord]) -> None:
    data = record_to_json(records[0])
    data["seller"]["name"] = "Firma <b>Test</b> & Syn sp. z o.o."
    record = InvoiceRecord.model_validate(data)
    html = render_invoice_html(record).replace(WORD_JOINER, "")  # joined at "/"
    assert "<b>Test</b>" not in html
    assert "&lt;b&gt;Test&lt;/b&gt; &amp; Syn" in html
    assert "http" not in html.lower()
    (page,) = _pdf_pages_text(render_invoice_pdf(record))
    assert "Firma <b>Test</b> & Syn sp. z o.o." in page


def test_external_resources_are_refused() -> None:
    with pytest.raises(ValueError, match="refusing to fetch"):
        _html_to_pdf('<p>x</p><img src="http://example.invalid/logo.png">')


# ------------------------------------------------- words are not split at "-" or "/"

HYPHENATED = [
    "e-learningowej",
    "Roll-up",
    "USB-C",
    "Kowalska-Nowakowska",
    "Czechowice-Dziedzice",
    "98/04",
    "g/m²",
    "FV/ODDZIAL-KRAKOW/2026/11/000140",
]


def _invoice(base: InvoiceRecord, **changes: Any) -> Invoice:
    """A lenient `Invoice` from a record with some fields replaced (no arithmetic checks)."""
    data = record_to_json(base)
    del data["defects"]
    for key, value in changes.items():
        data[key] = {**data[key], **value} if isinstance(value, dict) else value
    return Invoice.model_validate(data)


def _filled(base: InvoiceRecord, value: str, start: int) -> Invoice:
    """`value` after a growing run of short words in every free-text field, so that in some
    of the renders it lands at the end of a line in each column."""
    line = record_to_json(base)["lines"][0]
    lines = [
        {**line, "position": i, "name": f"{'ab ' * k}{value} koniec"}
        for i, k in enumerate(range(start, start + 6), start=1)
    ]
    return _invoice(
        base,
        lines=lines,
        place_of_issue=f"{'ab ' * (start // 6)}{value}",
        seller={"name": f"{'ab ' * start}{value} sp. z o.o.", "address_line1": f"ul. {value}"},
        buyer={"name": f"{'ab ' * (start + 3)}{value}", "address_line2": f"{'ab ' * start}{value}"},
    )


@pytest.mark.parametrize("value", HYPHENATED)
@pytest.mark.slow
def test_words_with_hyphens_or_slashes_reach_the_text_layer_whole(
    records: list[InvoiceRecord], value: str
) -> None:
    for start in range(0, 48, 6):
        invoice = _filled(records[0], value, start)
        page = " ".join(_pdf_pages_text(render_invoice_pdf(invoice)))  # long names: 2 pages
        assert "\ufffe" not in page, start
        text = " ".join(page.split())
        expected = [f"{'ab ' * k}{value} koniec" for k in range(start, start + 6)]
        expected += [f"{'ab ' * start}{value} sp. z o.o.", f"{'ab ' * (start + 3)}{value}"]
        assert [e for e in expected if e not in text] == [], start


def test_keep_words_joins_only_inside_words() -> None:
    wj = WORD_JOINER
    assert keep_words("Kowalska-Nowakowska") == f"Kowalska{wj}-{wj}Nowakowska"
    dash = "\u2013"  # en dash
    assert keep_words(f"98/04 a{dash}b") == f"98{wj}/{wj}04 a{wj}{dash}{wj}b"
    assert keep_words("a - b -c d- /") == "a - b -c d- /"
    assert keep_words("x</b>") == f"x&lt;{wj}/{wj}b&gt;"
    assert keep_together("FV 12/2026") == f"FV {wj}12{wj}/{wj}2026"


def test_invoice_number_stays_on_one_line(records: list[InvoiceRecord]) -> None:
    number = "FV 140/ODDZIAL-KRAKOW/2026/11"
    for start in range(0, 17):  # 15, 16: the number moves to its own line
        # Each prefix moves the spaces and slashes of the number to another position.
        invoice = _invoice(records[0], number=f"{'X' * start} {number}")
        (page,) = _pdf_pages_text(render_invoice_pdf(invoice))
        assert f"{'X' * start} {number}" in page  # raw text: no line break inside


def test_a_word_wider_than_its_cell_breaks_instead_of_overflowing(
    records: list[InvoiceRecord],
) -> None:
    word = "-".join(["Segment"] * 20)  # about 160 characters, no space
    invoice = _invoice(
        records[0],
        number="FV/" + "/".join(["ODDZIAL-KRAKOW"] * 8),
        place_of_issue=word,
        seller={"name": word, "address_line2": word},
        lines=[{**record_to_json(records[0])["lines"][0], "name": word, "unit": "m-c/szt."}],
    )
    pdf = render_invoice_pdf(invoice)
    document = pypdfium2.PdfDocument(pdf)
    try:
        assert len(document) == 1
        page = document[0]
        width, _ = page.get_size()
        right_margin = width - 15 / 25.4 * 72  # 15 mm page margin
        textpage = page.get_textpage()
        for index in range(textpage.count_chars()):
            if textpage.get_text_range(index, 1).isspace():
                continue
            _, _, right, _ = textpage.get_charbox(index)
            assert right <= right_margin + 0.5, (index, textpage.get_text_range(index, 1))
        text = textpage.get_text_range()
    finally:
        document.close()
    squashed = "".join(text.replace("\ufffe", "-").split())
    assert squashed.count(word) >= 3


# ------------------------------------------------------- lenient invoices, raw CSS


def test_lenient_invoice_without_optional_values_prints_no_none(
    records: list[InvoiceRecord],
) -> None:
    invoice = _invoice(records[0], payment={"form": "1", "bank_account": None})
    assert invoice.exemption_basis is None
    html = render_invoice_html(invoice)
    (page,) = _pdf_pages_text(render_invoice_pdf(invoice))
    for output in (html, page):
        assert "None" not in output
        assert "rachunku" not in output
        assert "zwolnienia" not in output


def test_none_prints_as_a_dash() -> None:
    from digital_mailroom.tools.synth.render_pdf import MISSING_VALUE, _environment

    assert _environment().from_string("[{{ x }}]").render(x=None) == f"[{MISSING_VALUE}]"


def test_stylesheets_are_inserted_raw(records: list[InvoiceRecord]) -> None:
    html = render_invoice_html(records[0])
    for name in ("common.css", "basic.css"):
        css = (TEMPLATES_DIR / name).read_text(encoding="utf-8")
        assert stylesheet(name) == css
        assert css in html


def test_jinja_syntax_in_a_stylesheet_is_not_interpreted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    css = "/* {# not a comment #} {{ not_a_variable }} {% raw %} */\nbody { margin: 0; }\n"
    (tmp_path / "x.css").write_text(css, encoding="utf-8")
    monkeypatch.setattr(render_pdf, "_TEMPLATES_DIR", tmp_path)
    assert stylesheet.__wrapped__("x.css") == css


@pytest.mark.parametrize("name", ["missing.css", "../render_pdf.py", "_base.html.j2", "/etc/x.css"])
def test_only_stylesheets_of_the_templates_directory_are_inserted(name: str) -> None:
    with pytest.raises(ValueError, match="stylesheet"):
        stylesheet.__wrapped__(name)
