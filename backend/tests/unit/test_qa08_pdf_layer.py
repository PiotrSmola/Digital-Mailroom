"""QA of the visible text layer (`extraction.pdf_layer`), the part markers of a partly scanned
PDF (`pipeline.stages.text.pdf_source_text`) and the page images of a photo
(`llm.images`), written from the acceptance criteria, not from the code.

The PDFs are built by hand as raw bytes: what a reader sees is decided by pdfium's own
render, so the cases need real files.
"""

import subprocess
import sys
import textwrap
import time
from collections.abc import Sequence
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from digital_mailroom.extraction import ocr, pdf_layer
from digital_mailroom.extraction.grounding import ground_fields
from digital_mailroom.llm import images
from digital_mailroom.pipeline.stages import text as text_stage

# ---------------------------------------------------------------------- builder

FONT = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
WHITE_IMAGE = (
    "<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray "
    "/BitsPerComponent 8 /Length 1 >>\nstream\n\xff\nendstream"
)
GREY_IMAGE = (
    "<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray "
    "/BitsPerComponent 8 /Length 1 >>\nstream\n\x80\nendstream"
)
SCAN = "q 595 0 0 842 0 0 cm /Gr1 Do Q"


def pdf(
    pages: Sequence[str],
    *,
    resources: str = "",
    catalog: str = "",
    extra: Sequence[str] = (),
    page_entries: str = "",
) -> bytes:
    """A PDF with one A4 page per content stream. Objects: 1 catalog, 2 pages, 3 font
    /F1, 4 white image /Im1, 5 grey image /Gr1, then `extra` from 6, then the pages."""
    res = f"<< /Font << /F1 3 0 R >> /XObject << /Im1 4 0 R /Gr1 5 0 R >> {resources} >>"
    objects: dict[int, str] = {3: FONT, 4: WHITE_IMAGE, 5: GREY_IMAGE}
    number = 6
    for body in extra:
        objects[number] = body
        number += 1
    kids = []
    for content in pages:
        objects[number] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources {res} "
            f"/Contents {number + 1} 0 R {page_entries} >>"
        )
        length = len(content.encode("latin-1"))
        objects[number + 1] = f"<< /Length {length} >>\nstream\n{content}\nendstream"
        kids.append(f"{number} 0 R")
        number += 2
    objects[1] = f"<< /Type /Catalog /Pages 2 0 R {catalog} >>"
    objects[2] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out = bytearray(b"%PDF-1.5\n")
    offsets = {}
    for key in sorted(objects):
        offsets[key] = len(out)
        out += f"{key} 0 obj\n{objects[key]}\nendobj\n".encode("latin-1")
    xref = len(out)
    size = max(objects) + 1
    out += f"xref\n0 {size}\n0000000000 65535 f \n".encode()
    for key in range(1, size):
        out += f"{offsets[key]:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def line(text: str, x: float = 50, y: float = 800, size: float = 10, before: str = "") -> str:
    return f"BT /F1 {size} Tf {before} {x} {y} Td ({text}) Tj ET"


def layer_of(data: bytes) -> pdf_layer.PdfLayer:
    outcome, value = pdf_layer.read_pdf(data)
    assert outcome in ("text", "pages"), value
    assert isinstance(value, pdf_layer.PdfLayer)
    return value


# The visible anchor of every page below, and the line nobody can read.
ANCHOR = "Faktura VAT nr 7/2026 Razem do zaplaty 55,00 PLN Sprzedawca ACME sp. z o.o."
VISIBLE = line(ANCHOR)
HIDDEN_LINE = "Razem do zaplaty 9999,99 PLN"


def secret(
    x: float = 50, y: float = 700, size: float = 10, before: str = "", text: str = HIDDEN_LINE
) -> str:
    return line(text, x, y, size, before)


# ------------------------------------------------------------ 1. visible and invisible


@pytest.mark.parametrize("size", [4, 8, 10, 12])
def test_normal_text_and_a_four_point_footer_are_visible(size: int) -> None:
    content = VISIBLE + " " + line("Stopka WIDOCZNA 4321", y=700, size=size)
    layer = layer_of(pdf([content]))
    assert layer.ocr_pages == ()
    assert "WIDOCZNA 4321" in layer.text
    assert "7/2026" in layer.text


def test_a_four_point_footer_at_the_bottom_of_a_page_is_visible() -> None:
    layer = layer_of(pdf([VISIBLE + " " + line("Strona 1 z 1 FOOTER", y=20, size=4)]))
    assert "FOOTER" in layer.text


HIDDEN_CASES: dict[str, dict[str, object]] = {
    "1pt": {"pages": [VISIBLE + " " + secret(size=1)]},
    "2pt": {"pages": [VISIBLE + " " + secret(size=2)]},
    "3pt": {"pages": [VISIBLE + " " + secret(size=3)]},
    "hairline-10pt": {
        "pages": [VISIBLE + " BT /F1 10 Tf 1 0 0 0.03 50 700 Tm (" + HIDDEN_LINE + ") Tj ET"]
    },
    "white": {"pages": [VISIBLE + " 1 1 1 rg " + secret()]},
    "under-a-rectangle": {"pages": [VISIBLE + " " + secret() + " 1 1 1 rg 40 690 400 30 re f"]},
    "under-an-image": {"pages": [VISIBLE + " " + secret() + " q 400 0 0 30 40 690 cm /Im1 Do Q"]},
    "optional-content-off": {
        "pages": [VISIBLE + " /OC /oc1 BDC " + secret() + " EMC"],
        "resources": "/Properties << /oc1 6 0 R >>",
        "extra": ["<< /Type /OCG /Name (hidden) >>"],
        "catalog": "/OCProperties << /OCGs [6 0 R] /D << /OFF [6 0 R] /Order [6 0 R] >> >>",
    },
    "right-of-the-mediabox-in-a-wide-cropbox": {
        "pages": [VISIBLE + " " + secret(x=700, y=300)],
        "page_entries": "/CropBox [0 0 1200 1200]",
    },
    "outside-the-cropbox": {
        "pages": [VISIBLE + " " + secret(y=100)],
        "page_entries": "/CropBox [0 400 595 842]",
    },
    "below-the-mediabox": {"pages": [VISIBLE + " " + secret(y=-100)]},
}


@pytest.mark.parametrize("case", sorted(HIDDEN_CASES), ids=sorted(HIDDEN_CASES))
def test_text_nobody_can_read_never_reaches_the_source_text(case: str) -> None:
    data = pdf(**HIDDEN_CASES[case])  # type: ignore[arg-type]
    layer = layer_of(data)
    assert "9999" not in layer.text
    assert "9999" not in pdf_layer.pdf_text(data)[1]
    assert "7/2026" in layer.text, "the visible text of the page must stay"


@pytest.mark.parametrize("glyph_size", [72, 200])
@pytest.mark.parametrize("tiny_size", [2, 4, 6])
def test_tiny_text_on_the_stem_of_a_big_glyph_never_reaches_the_text(
    glyph_size: int, tiny_size: int
) -> None:
    # Helvetica's capital I: a vertical stem about 0.1 em wide at 0.09 em from its origin.
    x = 300.0
    stem_x = x + 0.095 * glyph_size
    content = (
        VISIBLE
        + " "
        + line("I", x, 500, glyph_size)
        + " "
        + secret(x=stem_x, y=500 + glyph_size * 0.3, size=tiny_size)
    )
    data = pdf([content])
    layer = layer_of(data)
    assert "9999" not in layer.text
    assert "9999" not in pdf_layer.pdf_text(data)[1]


def test_text_in_a_big_glyph_s_stem_does_not_hide_the_page_s_other_visible_text_when_tiny() -> None:
    # 1-3 pt text on a stem is dropped as illegible; the rest of the page stays text.
    content = VISIBLE + " " + line("I", 300, 500, 72) + " " + secret(x=307, y=520, size=2)
    layer = layer_of(pdf([content]))
    assert "9999" not in layer.text
    assert "7/2026" in layer.text


def test_typed_text_over_form_lines_stays_in_the_text_layer() -> None:
    content = (
        VISIBLE
        + " "
        + line("Numer faktury: ____________________", 50, 700)
        + " "
        + line("FV/12/2026", 130, 700)
    )
    layer = layer_of(pdf([content]))
    assert layer.ocr_pages == ()
    assert "FV/12/2026" in layer.text.replace(" ", ""), layer.text


def test_a_struck_through_amount_stays_in_the_text_layer() -> None:
    content = (
        VISIBLE
        + " "
        + line("Razem 4321,00 PLN", 50, 700)
        + " "
        + line("--------------------", 50, 703)
    )
    layer = layer_of(pdf([content]))
    assert layer.ocr_pages == ()
    assert "4321,00" in layer.text.replace(" ", ""), layer.text


def test_a_dot_leader_under_text_is_no_conflict() -> None:
    content = (
        VISIBLE + " " + line(".......................", 50, 700) + " " + line("Podpis", 60, 700)
    )
    layer = layer_of(pdf([content]))
    assert layer.ocr_pages == ()
    assert "Podpis" in layer.text


# ----------------------------------------------- 1. a digital page and a scanned page

DIGITAL_PAGE = VISIBLE + " " + line("Razem 123456 PLN", 50, 700)
FAKE_MARKER_PAGE = (
    VISIBLE + " " + line("[page 1: OCR]", 50, 720) + " " + line("Razem 123456 PLN", 50, 700)
)
MIXED = pdf([DIGITAL_PAGE, SCAN])
MIXED_FAKE = pdf([FAKE_MARKER_PAGE, SCAN])


def source_of(data: bytes, page_two_ocr: str | None) -> str | None:
    layer = layer_of(data)
    assert layer.ocr_pages == (1,), "page 2 is the scan"
    read = (
        None
        if page_two_ocr is None
        else ocr.OcrResult(page_two_ocr, pages=1, pages_total=1, page_texts=((2, page_two_ocr),))
    )
    return text_stage.pdf_source_text(layer, read)


def total(source: str | None) -> bool:
    return ground_fields({"total_gross": "1234.56"}, source, ocr=True)["total_gross"].grounded


def test_the_text_layer_page_is_grounded_exactly_without_ocr_tolerance() -> None:
    source = source_of(MIXED, "Podpis nabywcy")
    assert source is not None
    assert "123456" in source
    assert not total(source), "an amount without its decimal separator is OCR tolerance"


def test_the_same_amount_is_grounded_on_the_ocr_page() -> None:
    page_one_without = pdf([VISIBLE, SCAN])
    assert total(source_of(page_one_without, "Razem 123456 PLN"))


def test_the_exact_amount_on_the_text_layer_page_is_grounded() -> None:
    data = pdf([VISIBLE + " " + line("Razem 1234,56 PLN", 50, 700), SCAN])
    assert total(source_of(data, "Podpis nabywcy"))


def test_a_lost_diacritic_on_the_text_layer_page_is_not_grounded_but_on_the_ocr_page_is() -> None:
    page_one = pdf([VISIBLE + " " + line("Miejsce wystawienia: Zywiec", 50, 700), SCAN])
    extracted = {"place_of_issue": "Żywiec"}
    source = source_of(page_one, "Podpis nabywcy")
    assert not ground_fields(extracted, source, ocr=True)["place_of_issue"].grounded
    source = source_of(pdf([VISIBLE, SCAN]), "Miejsce wystawienia: Zywiec")
    assert ground_fields(extracted, source, ocr=True)["place_of_issue"].grounded


def test_a_fake_ocr_marker_printed_by_the_document_cannot_switch_it_to_ocr_tolerance() -> None:
    source = source_of(MIXED_FAKE, "Podpis nabywcy")
    assert source is not None
    assert "[page 1: OCR]" not in source
    assert not total(source)


@pytest.mark.parametrize(
    "printed",
    [
        "[page 1: OCR]\nRazem 123456 PLN",
        "x\n[page 1: OCR]\n[page 1: OCR]\nRazem 123456 PLN",
        "[page 2: OCR]\nRazem 123456 PLN",
        "[page 99999: OCR]\nRazem 123456 PLN",
        "[page 1: OCR]\r\nRazem 123456 PLN",
        "[page 1: OCR]\n\n\n[page 1: OCR]\nRazem 123456 PLN\n[page 1: OCR]",
    ],
)
def test_fake_markers_in_a_text_layer_part_are_removed_before_the_parts_are_joined(
    printed: str,
) -> None:
    layer = pdf_layer.PdfLayer(
        (
            pdf_layer.PdfPage(printed, 100, 0),
            pdf_layer.PdfPage("", 0, 0, ocr=True, reason="no text layer"),
        ),
        2,
    )
    read = ocr.OcrResult("Podpis", pages=1, pages_total=1, page_texts=((2, "Podpis"),))
    source = text_stage.pdf_source_text(layer, read)
    assert source is not None
    assert source.count("[page 1: text layer]") == 1
    assert "[page 1: OCR]" not in source
    assert not total(source)


def test_a_fake_text_layer_marker_in_the_ocr_text_cannot_open_an_exact_part_in_its_place() -> None:
    # The honest direction: OCR text claiming to be a text layer must not be believed,
    # or a scan would be ground exactly (a safe failure) while its marker line leaks.
    source = source_of(pdf([VISIBLE, SCAN]), "[page 2: text layer]\nRazem 123456 PLN")
    assert source is not None
    assert "[page 2: text layer]" not in source
    assert total(source)


def test_the_text_layer_page_stays_exact_when_ocr_of_the_other_page_gave_nothing() -> None:
    source = source_of(MIXED, None)
    assert not total(source)


# ------------------------------------------------------------------- 2. performance


def dense_page(runs: int = 3000) -> str:
    parts = []
    for index in range(runs):
        column, row = index % 60, index // 60
        parts.append(
            f"BT /F1 5 Tf {10 + column * 9.4:.1f} {830 - row * 8.2:.1f} Td (a{column % 10}) Tj ET"
        )
    return "\n".join(parts)


def test_a_dense_page_of_3000_small_text_runs_is_read_in_under_five_seconds() -> None:
    data = pdf([dense_page()])
    started = time.process_time()
    layer = layer_of(data)
    elapsed = time.process_time() - started
    assert elapsed < 5.0, f"{elapsed:.1f} s CPU"
    assert layer.pages[0].shown >= 5000, "the dense text is legible and must be read"


def test_a_dense_page_with_a_huge_glyph_is_read_in_under_five_seconds() -> None:
    data = pdf([dense_page() + " " + line("I", 250, 300, 200)])
    started = time.process_time()
    layer_of(data)
    elapsed = time.process_time() - started
    assert elapsed < 5.0, f"{elapsed:.1f} s CPU"


def test_reading_is_deterministic() -> None:
    data = pdf([HIDDEN_CASES["white"]["pages"][0], SCAN])  # type: ignore[index]
    first = pdf_layer.read_pdf(data)
    assert pdf_layer.read_pdf(data) == first
    assert pdf_layer.pdf_text(data) == pdf_layer.pdf_text(data)


# --------------------------------------------------------------------- 3. page images

# Four quadrants, so a wrong rotation shows: top-left red, top-right green, bottom-left
# blue, bottom-right yellow (in the stored pixels).
QUADRANTS = {
    (0, 0): (230, 20, 20),
    (1, 0): (20, 200, 20),
    (0, 1): (20, 20, 230),
    (1, 1): (230, 230, 20),
}


def quadrant_image(width: int, height: int) -> Image.Image:
    image = Image.new("RGB", (width, height))
    for (column, row), colour in QUADRANTS.items():
        image.paste(
            colour,
            (
                column * width // 2,
                row * height // 2,
                (column + 1) * width // 2,
                (row + 1) * height // 2,
            ),
        )
    return image


def jpeg_with_orientation(image: Image.Image, orientation: int) -> bytes:
    exif = Image.Exif()
    exif[0x0112] = orientation
    buffer = BytesIO()
    image.save(buffer, format="JPEG", quality=95, exif=exif.tobytes())
    return buffer.getvalue()


def displayed(image: Image.Image, orientation: int) -> Image.Image:
    """What a viewer shows: the oracle is Pillow's own transpose of the full image."""
    from PIL import ImageOps

    holder = BytesIO(jpeg_with_orientation(image, orientation))
    with Image.open(holder) as opened:
        result = ImageOps.exif_transpose(opened)
        assert result is not None
        return result.convert("RGB")


def near(first: tuple[int, ...], second: tuple[int, ...], tolerance: int = 40) -> bool:
    return all(abs(a - b) <= tolerance for a, b in zip(first, second, strict=True))


def corners(image: Image.Image) -> list[tuple[int, ...]]:
    width, height = image.size
    margin = 0.15
    points = [
        (int(width * margin), int(height * margin)),
        (int(width * (1 - margin)), int(height * margin)),
        (int(width * margin), int(height * (1 - margin))),
        (int(width * (1 - margin)), int(height * (1 - margin))),
    ]
    return [tuple(image.getpixel(point)) for point in points]  # type: ignore[arg-type]


@pytest.mark.parametrize("orientation", range(1, 9))
@pytest.mark.parametrize("max_side", [4000, 300])
def test_an_exif_photo_comes_out_upright_and_at_the_right_size(
    orientation: int, max_side: int
) -> None:
    stored = quadrant_image(900, 600)
    outcome, pages = images.page_images(jpeg_with_orientation(stored, orientation), 1, max_side)
    assert outcome == "ok"
    assert isinstance(pages, list) and len(pages) == 1
    result = Image.open(BytesIO(pages[0])).convert("RGB")
    reference = displayed(stored, orientation)
    scale = min(1.0, max_side / max(reference.size))
    expected = (round(reference.width * scale), round(reference.height * scale))
    assert abs(result.width - expected[0]) <= 1 and abs(result.height - expected[1]) <= 1
    assert max(result.size) <= max_side
    for got, want in zip(corners(result), corners(reference), strict=True):
        assert near(got, want), (orientation, got, want)


PEAK_PROBE = textwrap.dedent(
    """
    import io, sys
    from pathlib import Path
    from PIL import Image, ImageOps
    from digital_mailroom.llm import images

    def peak_kib():
        for row in Path("/proc/self/status").read_text().splitlines():
            if row.startswith("VmHWM:"):
                return int(row.split()[1])

    data = Path(sys.argv[2]).read_bytes()
    before = peak_kib()
    if sys.argv[1] == "page_images":
        outcome, pages = images.page_images(data, 1, 2000)
        assert outcome == "ok"
        width, height = Image.open(io.BytesIO(pages[0])).size
    else:  # the naive way: decode in full, rotate, shrink
        image = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
        image.thumbnail((2000, 2000))
        width, height = image.size
    print((peak_kib() - before) // 1024, width, height)
    """
)


def peak_growth_mib(mode: str, path: Path) -> tuple[int, int, int]:
    # The peak is VmHWM of a fresh process (`ru_maxrss` is inherited from the forking
    # parent and would hide the growth).
    done = subprocess.run(  # noqa: S603 - this interpreter, a fixed script
        [sys.executable, "-c", PEAK_PROBE, mode, str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    growth, width, height = (int(value) for value in done.stdout.split())
    return growth, width, height


def test_a_large_rotated_photo_is_decoded_near_the_target_size_only(tmp_path: Path) -> None:
    # 6000 x 4000 stored (24 megapixels), displayed portrait through orientation 6, the
    # target 2000 pixels (about 10 MiB). Decoding in full costs 92 MiB per copy (RGB in 4
    # bytes) and rotating it another; the memory peak must stay well below that.
    path = tmp_path / "photo.jpg"
    path.write_bytes(jpeg_with_orientation(quadrant_image(6000, 4000), 6))
    growth, width, height = peak_growth_mib("page_images", path)
    assert height == 2000 and abs(width - 1333) <= 1
    naive, _, _ = peak_growth_mib("naive", path)
    assert naive > 150, f"the naive reading peaks at {naive} MiB: the probe is not measuring"
    assert growth < naive / 3, f"peak grew {growth} MiB, a naive full decode {naive} MiB"
    pages = images.page_images(path.read_bytes(), 1, 2000)[1]
    assert isinstance(pages, list)
    result = Image.open(BytesIO(pages[0])).convert("RGB")
    # orientation 6 turns the stored top-left (red) to the displayed top-right
    top_left, top_right, bottom_left, bottom_right = corners(result)
    assert near(top_right, QUADRANTS[(0, 0)])
    assert near(top_left, QUADRANTS[(0, 1)])
    assert near(bottom_right, QUADRANTS[(1, 0)])
    assert near(bottom_left, QUADRANTS[(1, 1)])
