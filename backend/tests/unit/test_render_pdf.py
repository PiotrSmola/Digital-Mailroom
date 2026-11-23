from decimal import Decimal

import pypdfium2
import pytest

from digital_mailroom.domain.rules.bank_account import format_nrb
from digital_mailroom.domain.rules.nip import format_nip
from digital_mailroom.tools.synth.records import (
    InvoiceRecord,
    VatRate,
    generate_invoice_records,
    record_to_json,
)
from digital_mailroom.tools.synth.render_pdf import (
    PDF_LAYOUTS,
    _html_to_pdf,
    amount_in_words,
    format_amount,
    format_quantity,
    format_rate,
    render_invoice_html,
    render_invoice_pdf,
)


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
            expected = [
                f"Faktura VAT nr {record.number}",
                format_nip(record.seller.nip),
                format_nip(record.buyer.nip),
                record.issue_date.strftime("%d.%m.%Y"),
                record.sale_date.strftime("%d.%m.%Y"),
                record.payment.due_date.strftime("%d.%m.%Y"),
                f"Razem do zapłaty: {format_amount(record.total_gross)} PLN",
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
    html = render_invoice_html(record)
    assert "<b>Test</b>" not in html
    assert "&lt;b&gt;Test&lt;/b&gt; &amp; Syn" in html
    assert "http" not in html.lower()
    (page,) = _pdf_pages_text(render_invoice_pdf(record))
    assert "Firma <b>Test</b> & Syn sp. z o.o." in page


def test_external_resources_are_refused() -> None:
    with pytest.raises(ValueError, match="refusing to fetch"):
        _html_to_pdf('<p>x</p><img src="http://example.invalid/logo.png">')
