"""The test image can render PDFs: WeasyPrint, its system libraries and Polish fonts."""

import pypdfium2
from weasyprint import HTML

POLISH = "Zażółć gęślą jaźń ZAŻÓŁĆ GĘŚLĄ JAŹŃ"


def test_weasyprint_renders_polish_text_that_reads_back() -> None:
    html = f"<p style=\"font-family: 'DejaVu Sans'; white-space: nowrap\">{POLISH}</p>"
    pdf = HTML(string=html).write_pdf()
    assert isinstance(pdf, bytes)
    document = pypdfium2.PdfDocument(pdf)
    try:
        text = document[0].get_textpage().get_text_range()
    finally:
        document.close()
    assert text.strip() == POLISH
