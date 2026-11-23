"""`degrade.pdf_to_image`: one-page PDF to a deterministic scan- or phone-like JPEG."""

import hashlib
import io
import subprocess
import sys
from pathlib import Path

import pypdfium2
import pytest
from PIL import Image, ImageStat
from weasyprint import HTML

from digital_mailroom.tools.synth.degrade import IMAGE_PROFILES, pdf_to_image

# Invoice-like page: large heading, a table and 8-9 pt text, Polish diacritics.
INVOICE_HTML = """<!doctype html>
<html lang="pl"><head><meta charset="utf-8"><style>
  @page { size: A4; margin: 16mm; }
  body { font-family: 'DejaVu Sans'; font-size: 9pt; color: #111; }
  h1 { font-size: 22pt; margin: 0 0 4mm; }
  .parties { display: flex; gap: 10mm; margin-bottom: 6mm; }
  .parties div { flex: 1; }
  table { width: 100%; border-collapse: collapse; font-size: 8pt; }
  th, td { border: 0.6pt solid #444; padding: 1.5mm; text-align: left; }
  th { background: #e4e4e4; }
  td.num { text-align: right; }
  .small { font-size: 8pt; color: #333; }
  .total { font-size: 12pt; font-weight: bold; margin-top: 5mm; }
</style></head><body>
  <h1>Faktura VAT nr FV/2026/11/0457</h1>
  <p>Data wystawienia: 15.11.2026 &middot; Data sprzedaży: 14.11.2026 &middot; Gdańsk</p>
  <div class="parties">
    <div><b>Sprzedawca</b><br>Przedsiębiorstwo Usługowe „Żuraw” Sp. z o.o.<br>
      ul. Świętojańska 12/4<br>81-372 Gdynia<br>NIP 583-274-10-92</div>
    <div><b>Nabywca</b><br>Cyfrowa Kancelaria Łódź S.A.<br>ul. Piotrkowska 101<br>
      90-425 Łódź<br>NIP 725-001-23-45</div>
  </div>
  <table>
    <tr><th>Lp.</th><th>Nazwa towaru lub usługi</th><th>J.m.</th><th>Ilość</th>
      <th>Cena netto</th><th>Wartość netto</th><th>VAT</th></tr>
    <tr><td>1</td><td>Serwis klimatyzacji &ndash; przegląd okresowy</td><td>usł.</td>
      <td class="num">1</td><td class="num">650,00</td><td class="num">650,00</td>
      <td>23%</td></tr>
    <tr><td>2</td><td>Wymiana filtra kabinowego węglowego</td><td>szt.</td>
      <td class="num">2,5</td><td class="num">48,20</td><td class="num">120,50</td>
      <td>23%</td></tr>
    <tr><td>3</td><td>Książka „Prawo podatkowe &ndash; zagadnienia”</td><td>szt.</td>
      <td class="num">3</td><td class="num">89,00</td><td class="num">267,00</td>
      <td>5%</td></tr>
  </table>
  <p class="total">Do zapłaty: 1 228,07 zł</p>
  <p class="small">Forma płatności: przelew &middot; Termin płatności: 29.11.2026<br>
    Rachunek: 61 1090 1014 0000 0712 1981 2874<br>
    Zażółć gęślą jaźń. ZAŻÓŁĆ GĘŚLĄ JAŹŃ. Uwagi: dziękujemy za terminową płatność.</p>
</body></html>"""


def _pdf(html: str) -> bytes:
    pdf = HTML(string=html).write_pdf()
    assert isinstance(pdf, bytes)
    return pdf


@pytest.fixture(scope="module")
def invoice_pdf() -> bytes:
    return _pdf(INVOICE_HTML)


def _open(jpeg: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(jpeg))
    image.load()
    return image


def test_profiles_are_the_documented_ones() -> None:
    assert IMAGE_PROFILES == ("scan", "phone")


@pytest.mark.parametrize("profile", IMAGE_PROFILES)
def test_returns_a_clean_rgb_jpeg(invoice_pdf: bytes, profile: str) -> None:
    jpeg = pdf_to_image(invoice_pdf, seed=7, profile=profile)
    image = _open(jpeg)
    assert image.format == "JPEG"
    assert image.mode == "RGB"
    assert not image.getexif()
    assert {"exif", "icc_profile", "comment", "xmp"}.isdisjoint(image.info)
    # Mostly light paper with clearly dark text: the page content survived.
    grey = image.convert("L")
    histogram = grey.histogram()
    dark_share = sum(histogram[:100]) / (image.width * image.height)
    assert 0.005 < dark_share < 0.3


def test_scan_keeps_the_page_size_at_200_dpi(invoice_pdf: bytes) -> None:
    image = _open(pdf_to_image(invoice_pdf, seed=1, profile="scan"))
    assert image.size == (1654, 2339)  # A4 at 200 dpi
    assert image.info["dpi"] == pytest.approx((200, 200))
    assert ImageStat.Stat(image.convert("L")).mean[0] > 180


def test_phone_puts_the_page_on_a_fixed_size_photo(invoice_pdf: bytes) -> None:
    image = _open(pdf_to_image(invoice_pdf, seed=1, profile="phone"))
    assert image.size == (1500, 2000)
    # The corners show the desk, not the page.
    corners = [(5, 5), (image.width - 6, 5), (5, image.height - 6)]
    assert all(min(image.getpixel(corner)) < 225 for corner in corners)  # type: ignore[arg-type]


@pytest.mark.parametrize("profile", IMAGE_PROFILES)
def test_same_arguments_give_the_same_bytes(invoice_pdf: bytes, profile: str) -> None:
    first = pdf_to_image(invoice_pdf, seed=42, profile=profile)
    assert pdf_to_image(invoice_pdf, seed=42, profile=profile) == first
    assert pdf_to_image(invoice_pdf, seed=43, profile=profile) != first


def test_output_is_identical_in_a_fresh_process(invoice_pdf: bytes, tmp_path: Path) -> None:
    source = tmp_path / "invoice.pdf"
    source.write_bytes(invoice_pdf)
    script = (
        "import hashlib, sys\n"
        "from pathlib import Path\n"
        "from digital_mailroom.tools.synth.degrade import pdf_to_image\n"
        "pdf = Path(sys.argv[1]).read_bytes()\n"
        "for profile in ('scan', 'phone'):\n"
        "    print(hashlib.sha256(pdf_to_image(pdf, seed=5, profile=profile)).hexdigest())\n"
    )
    result = subprocess.run(  # noqa: S603 - fixed interpreter and script
        [sys.executable, "-c", script, str(source)],
        capture_output=True,
        text=True,
        check=True,
        env={"PYTHONHASHSEED": "123", "PYTHONPATH": ":".join(sys.path)},
    )
    expected = [
        hashlib.sha256(pdf_to_image(invoice_pdf, seed=5, profile=profile)).hexdigest()
        for profile in ("scan", "phone")
    ]
    assert result.stdout.split() == expected


def test_unknown_profile_names_the_valid_ones(invoice_pdf: bytes) -> None:
    with pytest.raises(ValueError, match="scan, phone"):
        pdf_to_image(invoice_pdf, seed=1, profile="fax")


@pytest.mark.parametrize("data", [b"", b"not a pdf at all"])
def test_invalid_pdf_is_rejected(data: bytes) -> None:
    with pytest.raises(ValueError, match="not a readable PDF"):
        pdf_to_image(data, seed=1)


def test_pdf_with_two_pages_is_rejected() -> None:
    two_pages = INVOICE_HTML.replace(
        "</body>", '<p style="page-break-before: always">Strona 2</p></body>'
    )
    pdf = _pdf(two_pages)
    with pytest.raises(ValueError, match="got 2 pages"):
        pdf_to_image(pdf, seed=1)


def test_pdf_without_pages_is_rejected() -> None:
    document = pypdfium2.PdfDocument.new()
    document.new_page(595, 842)
    document.del_page(0)
    buffer = io.BytesIO()
    try:
        document.save(buffer)
    finally:
        document.close()
    assert b"/Count 0" in buffer.getvalue()
    # PDFium itself refuses to open a page-less document; either way it is a ValueError.
    with pytest.raises(ValueError, match="PDF"):
        pdf_to_image(buffer.getvalue(), seed=1)
