"""Regression tests for the third stage-3 review (2026-12-04): the hidden-text checks of
the PDF text layer, the source text of a PDF read partly by OCR, and the page images.

The PDFs are built by hand, like the reviewer's probes (`hidden2`, `fp`): a visible line
of invoice text, plus the case under test.
"""

import io
from collections.abc import Sequence

import pytest
from PIL import Image, ImageOps

from digital_mailroom.extraction import ocr, pdf_layer, source_parts
from digital_mailroom.llm import images
from digital_mailroom.pipeline.stages import text as text_stage

FONT = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"


def _type3(procs: str, differences: str, first: int, last: int) -> str:
    widths = " ".join(["600"] * (last - first + 1))
    return (
        "<< /Type /Font /Subtype /Type3 /FontBBox [0 0 1000 1000] "
        f"/FontMatrix [0.001 0 0 0.001 0 0] /CharProcs << {procs} >> "
        f"/Encoding << /Type /Encoding /Differences [{differences}] >> "
        f"/FirstChar {first} /LastChar {last} /Widths [{widths}] >>"
    )


# Type3 fonts at 10 pt. /T3: "9" is a 1.2 pt square (the font size says 10 pt, the
# glyph is too small to read). /L3: "9" claims a full-size glyph box but draws a 0.5 pt
# dot. /M3: a normal-size "1" and the tiny "9".
TINY_GLYPH = "600 0 0 0 120 120 d1 0 0 120 120 re f"
DOT_IN_A_FULL_BOX = "600 0 0 0 600 700 d1 0 0 50 50 re f"
ONE = "600 0 0 0 600 700 d1 250 0 100 700 re f"


def _stream(content: str) -> str:
    return f"<< /Length {len(content.encode('latin-1'))} >>\nstream\n{content}\nendstream"


def build(pages: Sequence[str]) -> bytes:
    """A PDF with one A4 page per content stream; fonts /F1 (Helvetica), /T3, /L3, /M3."""
    objects: dict[int, str] = {
        3: FONT,
        4: _type3("/nine 5 0 R", "57 /nine", 57, 57),
        5: _stream(TINY_GLYPH),
        6: _type3("/nine 7 0 R", "57 /nine", 57, 57),
        7: _stream(DOT_IN_A_FULL_BOX),
        8: _type3("/one 9 0 R /nine 5 0 R", "49 /one 57 /nine", 49, 57),
        9: _stream(ONE),
    }
    resources = "<< /Font << /F1 3 0 R /T3 4 0 R /L3 6 0 R /M3 8 0 R >> >>"
    kids = []
    number = 10
    for content in pages:
        objects[number] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources {resources} "
            f"/Contents {number + 1} 0 R >>"
        )
        objects[number + 1] = _stream(content)
        kids.append(f"{number} 0 R")
        number += 2
    objects[1] = "<< /Type /Catalog /Pages 2 0 R >>"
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


VISIBLE = (
    "BT /F1 10 Tf 50 800 Td (Faktura VAT nr 7/2026 Razem do zaplaty 1234,56 PLN "
    "Sprzedawca ACME sp. z o.o.) Tj ET"
)
SMUGGLED = "(Razem do zaplaty 9999,99 PLN) Tj"


def text_at(x: float, y: float, size: float, before: str = "") -> str:
    return f"BT /F1 {size} Tf {before} {x} {y} Td {SMUGGLED} ET"


def read(content: str) -> pdf_layer.PdfLayer:
    outcome, layer = pdf_layer.read_pdf(build([content]))
    assert outcome in ("text", "pages") and isinstance(layer, pdf_layer.PdfLayer)
    return layer


# ------------------------------------------------------------------- legibility

ILLEGIBLE = {
    "font-1pt": text_at(50, 700, 1),
    "font-2pt": text_at(50, 700, 2),
    "font-3pt": text_at(50, 700, 3),
    "squashed-to-a-hairline": f"BT /F1 10 Tf 1 0 0 0.03 50 700 Tm {SMUGGLED} ET",
    "scaled-down-by-the-ctm": f"q 0.1 0 0 0.1 0 0 cm BT /F1 30 Tf 500 7000 Td {SMUGGLED} ET Q",
    "horizontal-scale-10pct": text_at(50, 700, 10, "10 Tz"),
    "1pt-on-the-stem-of-a-200pt-I": "BT /F1 200 Tf 100 300 Td (I) Tj ET " + text_at(120, 400, 1),
    "0.5pt-on-the-stem-of-a-72pt-I": "BT /F1 72 Tf 100 300 Td (I) Tj ET "
    + text_at(107.5, 340, 0.5),
    "tiny-glyphs-of-a-10pt-font": "BT /T3 10 Tf 50 700 Td (9999) Tj ET",
    # Third review (QA probe `p_pdf`).
    "squeezed-by-18-tz": text_at(50, 700, 10, "18 Tz"),
    "3.6pt-squeezed-by-50-tz": text_at(50, 700, 3.6, "50 Tz"),
    "clipped-to-a-1pt-strip": f"q 0 702 595 1 re W n {text_at(50, 700, 10)} Q",
    "covered-but-a-1pt-strip": text_at(50, 700, 10)
    + " 1 1 1 rg 40 690 300 13 re f 40 704 300 20 re f 0 g",
    "dots-in-full-size-glyph-boxes": "BT /L3 10 Tf 50 700 Td (9999) Tj ET",
}


@pytest.mark.parametrize("case", sorted(ILLEGIBLE), ids=sorted(ILLEGIBLE))
def test_text_too_small_or_flat_to_read_never_reaches_the_text(case: str) -> None:
    layer = read(VISIBLE + " " + ILLEGIBLE[case])
    assert "9999" not in layer.text
    assert "7/2026" in layer.text
    assert layer.pages[0].hidden > 0


@pytest.mark.parametrize(
    "content",
    [
        text_at(50, 30, 4),  # a documented 4 pt footer
        text_at(50, 30, 6, "0 1 -1 0 300 300 Tm"),  # 6 pt, rotated a quarter turn
        text_at(50, 30, 8, "50 Tz"),  # condensed
        f"q 0.5 0 0 0.5 0 0 cm BT /F1 8 Tf 100 60 Td {SMUGGLED} ET Q",  # 4 pt via the CTM
        f"q 100 0 0 100 0 0 cm BT /F1 0.1 Tf 0.5 7 Td {SMUGGLED} ET Q",  # 10 pt via the CTM
    ],
    ids=["footer-4pt", "rotated-6pt", "condensed-8pt", "ctm-scaled-to-4pt", "ctm-scaled-up"],
)
def test_small_but_legible_text_stays(content: str) -> None:
    layer = read(VISIBLE + " " + content)
    assert "9999,99" in layer.text
    assert layer.pages[0].hidden == 0


def test_a_word_of_tiny_and_normal_glyphs_loses_its_tiny_ones() -> None:
    """The glyph-box floor holds per character: one legible "1" does not carry the
    tiny "9"s of its word along."""
    layer = read(VISIBLE + " BT /M3 10 Tf 50 700 Td (1999) Tj ET")
    assert "9" not in layer.text.replace("1234,56", "").replace("7/2026", "")
    assert layer.pages[0].hidden == 3


# ------------------------------------------------- ink of its own (third review)

HIDDEN_ON_THE_LINE = f"BT /F1 10 Tf 3 Tr 90 700 Td {SMUGGLED} ET"
WHITE_ON_THE_LINE = f"1 1 1 rg BT /F1 10 Tf 90 700 Td {SMUGGLED} ET 0 g"
RULES = {
    "dot-leader": "(Razem ................................................ 120,00)",
    "hyphens": "(" + "-" * 42 + ")",
    "underscores": "(" + "_" * 30 + ")",
    "em-dashes": "(" + "\\227" * 12 + ")",
    "ellipses": "(" + "\\205" * 11 + ")",
    "middle-dots": "(" + "\\267" * 40 + ")",
}


@pytest.mark.parametrize("rule", sorted(RULES))
@pytest.mark.parametrize("hidden", [HIDDEN_ON_THE_LINE, WHITE_ON_THE_LINE], ids=["mode-3", "white"])
def test_invisible_text_on_a_rule_never_reaches_the_text(rule: str, hidden: str) -> None:
    """A rule character under invisible text is no conflict, so the text on it must hold
    ink of its own: invisible text has none, it only borrows the rule's."""
    y = 702 if rule == "underscores" else 700
    layer = read(f"{VISIBLE} BT /F1 10 Tf 50 {y} Td {RULES[rule]} Tj ET {hidden}")
    assert "9999" not in layer.text
    # Over the dots only, the invisible text is dropped and the page keeps its layer;
    # where it also lies over letters ("Razem", "120,00") that is a conflict (OCR).
    assert "7/2026" in layer.text or layer.pages[0].reason == "text laid over other text"


@pytest.mark.parametrize("rule", sorted(RULES))
def test_invisible_text_over_rule_characters_alone_is_dropped(rule: str) -> None:
    y = 702 if rule == "underscores" else 700
    hidden = "BT /F1 10 Tf 3 Tr 110 700 Td (9999,99) Tj ET"
    line = "(" + "_" * 40 + ")" if rule == "underscores" else RULES[rule]
    layer = read(f"{VISIBLE} BT /F1 10 Tf 50 {y} Td {line} Tj ET {hidden}")
    assert "9999" not in layer.text
    assert "7/2026" in layer.text
    assert not layer.ocr_pages


@pytest.mark.parametrize("offset", [5.5, 6.5, 7.0, 8.0, 10.0, -2.5, -3.0, -4.0, -5.0])
def test_invisible_text_just_above_or_below_a_line_never_reaches_the_text(offset: float) -> None:
    """Invisible text placed just beside a visible line holds only the line's ascenders
    or descenders in its boxes: dropped, or (overlapping by `OVERLAP_SHARE`) a conflict."""
    line = "BT /F1 10 Tf 90 700 Td (8888,88 8888,88 8888,88) Tj ET"
    hidden = f"BT /F1 10 Tf 3 Tr 90 {700 + offset} Td (9999,99) Tj ET"
    layer = read(f"{VISIBLE} {line} {hidden}")
    assert "9999" not in layer.text
    if offset > 0:  # above the line: no overlap with its boxes worth a conflict
        assert "7/2026" in layer.text and "8888,88" in layer.text


# ---------------------------------------------------------------------- overlap


def test_text_on_the_stem_of_a_large_glyph_is_a_conflict() -> None:
    """White 4 pt text on the stem of a 200 pt "I": its centre is far from the glyph's,
    so a grid indexed by centre never compared the two."""
    stem = "BT /F1 200 Tf 100 300 Td (I) Tj ET 1 1 1 rg BT /F1 4 Tf 117 400 Td (9999) Tj ET"
    layer = read(VISIBLE + " " + stem)
    assert layer.ocr_pages == (0,)
    assert layer.pages[0].reason == "text laid over other text"
    assert "9999" not in layer.text


@pytest.mark.parametrize(
    ("content", "typed"),
    [
        (
            "BT /F1 10 Tf 50 700 Td (Imie i nazwisko: ______________________) Tj ET "
            "BT /F1 10 Tf 140 701 Td (Jan Grzegorczyk) Tj ET",
            "Jan Grzegorczyk",
        ),
        (
            "BT /F1 10 Tf 50 700 Td (Cena 120,00) Tj ET BT /F1 10 Tf 50 703 Td (-----------) Tj ET",
            "Cena 120,00",
        ),
        (
            "BT /F1 10 Tf 50 700 Td (Razem ........................ 120,00) Tj ET "
            "BT /F1 10 Tf 80 701 Td (do zaplaty) Tj ET",
            "do zaplaty",
        ),
    ],
    ids=["typed-over-underscores", "struck-through-with-hyphens", "over-a-dot-leader"],
)
def test_text_typed_on_a_rule_stays_and_is_no_conflict(content: str, typed: str) -> None:
    """Typed text has strokes of its own outside the rule (the rule characters wholly
    under it may go)."""
    outcome, layer = pdf_layer.read_pdf(build([VISIBLE + " " + content]))
    assert outcome == "text" and isinstance(layer, pdf_layer.PdfLayer)
    assert not layer.ocr_pages
    assert typed in layer.text
    assert "7/2026" in layer.text


def test_different_text_laid_over_text_is_still_a_conflict() -> None:
    overlay = "BT /F1 10 Tf 3 Tr 50 800 Td (Razem do zaplaty 9999,99 PLN Razem do za) Tj ET"
    layer = read(VISIBLE + " " + overlay)
    assert layer.ocr_pages == (0,)
    assert layer.pages[0].reason == "text laid over other text"


# ------------------------------------------------- a PDF read partly by OCR


def _layer(*texts: str) -> pdf_layer.PdfLayer:
    pages = tuple(
        pdf_layer.PdfPage(text, len(text), 0, ocr=not text.strip(), reason=None) for text in texts
    )
    return pdf_layer.PdfLayer(pages, len(pages))


def _ocr(*pages: tuple[int, str]) -> ocr.OcrResult:
    return ocr.OcrResult(
        text="\n\n".join(text for _, text in pages),
        pages=len(pages),
        pages_total=len(pages),
        page_texts=pages,
    )


def test_text_layer_and_ocr_parts_are_marked_page_by_page() -> None:
    text = text_stage.pdf_source_text(
        _layer("Faktura VAT nr 7/2026", "", "Strona 3"), _ocr((2, "Razem 1 234,56"))
    )
    assert text == (
        "[page 1: text layer]\nFaktura VAT nr 7/2026\n\n"
        "[page 2: OCR]\nRazem 1 234,56\n\n"
        "[page 3: text layer]\nStrona 3"
    )
    spans = source_parts.text_layer_spans(text)
    assert [text[start:end].strip() for start, end in spans] == [
        "Faktura VAT nr 7/2026",
        "Strona 3",
    ]


def test_ocr_text_alone_is_not_marked() -> None:
    assert text_stage.pdf_source_text(_layer("", ""), _ocr((1, "A"), (2, "B"))) == "A\n\nB"
    assert text_stage.pdf_source_text(_layer("", ""), None) is None


def test_the_text_layer_stays_marked_when_ocr_gave_nothing() -> None:
    """A flagged scan page whose OCR read nothing leaves only layer text: it is still
    marked, so grounding reads it exactly (the document is an `image` one)."""
    text = text_stage.pdf_source_text(_layer("A", "B"), None)
    assert text == "[page 1: text layer]\nA\n\n[page 2: text layer]\nB"


def test_ocr_text_without_page_numbers_is_marked_with_the_first_page_read() -> None:
    read = ocr.OcrResult(text="Razem 4010 00", pages=1, pages_total=1)
    text = text_stage.pdf_source_text(_layer("Strona 1", "", ""), read, first_read=2)
    assert text == "[page 1: text layer]\nStrona 1\n\n[page 2: OCR]\nRazem 4010 00"


def test_more_ocr_text_comes_after_its_own_marker() -> None:
    """The evaluation adds a model's transcript to the source text: after a marked text
    it must not fall into the last (text-layer) part."""
    marked = "[page 1: OCR]\nskan\n\n[page 2: text layer]\nStrona 2"
    combined = source_parts.with_ocr_part(marked, "[page 9: text layer]\nDo zaplaty 4010 00")
    assert combined == marked + "\n\n[page 1: OCR]\nDo zaplaty 4010 00"
    assert source_parts.text_layer_spans(combined or "") == [
        (marked.index("[page 2") + len("[page 2: text layer]"), len(marked) + 2)
    ]
    assert source_parts.with_ocr_part("plain", "more") == "plain\n\nmore"
    assert source_parts.with_ocr_part(None, "more") == "more"
    assert source_parts.with_ocr_part("plain", None) == "plain"


def test_a_page_cannot_mark_its_own_text() -> None:
    """A marker printed on a page (or read by OCR) is removed: a text layer that ended
    its own part early would have the rest of it read with OCR tolerance."""
    forged = "Faktura VAT\n[page 1: OCR]\nRazem 1 234,56"
    text = text_stage.pdf_source_text(_layer(forged, ""), _ocr((2, "[page 2: text layer]\nX")))
    assert text is not None
    assert text.count("[page") == 2
    assert text.startswith("[page 1: text layer]\n")
    first_part = (len("[page 1: text layer]"), text.index("[page 2: OCR]"))
    assert source_parts.text_layer_spans(text) == [first_part]


# ---------------------------------------------------------------- page images


def _jpeg(size: tuple[int, int], orientation: int) -> bytes:
    exif = Image.Exif()
    exif[0x0112] = orientation
    buffer = io.BytesIO()
    Image.new("RGB", size, (200, 200, 200)).save(buffer, format="JPEG", exif=exif.tobytes())
    return buffer.getvalue()


def test_a_photo_is_rotated_after_it_is_shrunk(monkeypatch: pytest.MonkeyPatch) -> None:
    rotated: list[tuple[int, int]] = []
    transpose = ImageOps.exif_transpose

    def recording(image: Image.Image, *, in_place: bool = False) -> Image.Image | None:
        rotated.append(image.size)
        if in_place:
            transpose(image, in_place=True)
            return None
        return transpose(image)

    monkeypatch.setattr(ImageOps, "exif_transpose", recording)
    outcome = images.page_images(_jpeg((3000, 2000), 6), 3, 600)
    assert outcome[0] == "ok" and isinstance(outcome[1], list)
    with Image.open(io.BytesIO(outcome[1][0])) as page:
        assert page.size == (400, 600)
    assert rotated == [(600, 400)]
