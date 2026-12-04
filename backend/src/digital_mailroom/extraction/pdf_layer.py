"""The text layer of a PDF as a reader sees it, and the pages OCR must read (pdfium).

A text layer can hold text nobody reads: drawn invisibly (render mode 3, the OCR layer
of a searchable scan), in white or fully transparent, too small or squashed too flat to
be read, clipped away, covered by an image or a rectangle, in an optional-content layer
that is off, outside the visible page. Such text must not reach the source text:
grounding would then confirm values a person never sees on the page. So visibility is
decided from pixels and from the size of the text, per page and per character:

1. The page is rendered twice at `RENDER_SCALE` (72 dpi, one pixel per point): as it
   is, and from a second copy of the document whose text objects (in forms too) are all
   set to render mode 3. pdfium renders the effective page box (the CropBox within the
   MediaBox), honours optional content, clipping, transparency and annotations, so the
   two renders differ exactly where text paints visible pixels.
2. A character is visible when its box (`FPDFText_GetCharBox`, mapped to the render)
   holds pixels that differ by more than `INK_DIFFERENCE`, and it is legible: its font
   size scaled by its matrix (text matrix, `Tz`, the CTM and form matrices, and the
   render's own scale) is at least `MIN_TEXT_HEIGHT` across the baseline and
   `MIN_TEXT_WIDTH` along it, and the word it belongs to has a letter or digit whose
   glyph box reaches `MIN_GLYPH_BOX` (a font that draws its glyphs tiny). A 4 pt footer
   is legible; 1-3 pt text, or 10 pt text squashed to a hairline (`1 0 0 0.03 Tm`),
   paints pixels but cannot be read. Invisible characters are dropped; whitespace and
   the line breaks pdfium adds are kept.
3. Visible characters of different text whose boxes overlap (by `OVERLAP_SHARE` of the
   smaller box) are a conflict: invisible text laid over visible text would otherwise
   pass as visible, because the visible text under it changes the same pixels. Each box
   is indexed in every grid cell it covers, so small text on the stem of a large glyph
   is compared with that glyph. Underscores, hyphens, dashes and dots
   (`RULE_CHARACTERS`) draw lines (a form's `____`, a strike-through `-----`, a dot
   leader) and take no part: text typed on them is no conflict.
4. A page needs OCR (`PdfPage.ocr`) when its non-text content holds ink (more than
   `CONTENT_INK_SHARE` of the render without text darker than `CONTENT_INK_LEVEL`: a
   scan) and it shows little text of its own (fewer than `MIN_PAGE_TEXT_CHARS` visible
   characters) or mostly invisible text (a searchable scan), and always on a conflict
   (its text layer is then dropped altogether).

The functions are blocking and meant for a child process
(`pipeline.isolation.run_isolated`): `pdf_text` returns its expected failure as a value.
"""

import ctypes
import dataclasses
import functools
import math
from collections.abc import Callable, Iterator
from typing import Final, Literal

import pypdfium2
import pypdfium2.raw as pdfium_c
from PIL import Image, ImageChops

# Text is read from at most this many pages (an invoice has one or two).
MAX_PDF_TEXT_PAGES: Final = 50
# The render that decides visibility: 72 dpi, one pixel per point.
RENDER_SCALE: Final = 1.0
# Legibility, in render pixels (points at 72 dpi): a character's font size scaled by its
# matrix, across the baseline (a 4 pt footer is legible, 3 pt text is not) and along it
# (`Tz` or a matrix squashing the glyphs into one another).
MIN_TEXT_HEIGHT: Final = 3.5
MIN_TEXT_WIDTH: Final = 1.75
# A word whose letters and digits all have glyph boxes smaller than this (render pixels)
# in both directions is not legible either, whatever its font size says.
MIN_GLYPH_BOX: Final = 1.5
# A pixel that differs by more than this (0-255) between the two renders is text ink.
INK_DIFFERENCE: Final = 24
# Content: pixels of the render without text darker than this, more than this share.
CONTENT_INK_LEVEL: Final = 200
CONTENT_INK_SHARE: Final = 0.005
# A page with fewer visible characters (not whitespace) than this shows little text.
MIN_PAGE_TEXT_CHARS: Final = 50
# Two visible characters of different text overlapping by this share of the smaller box
# are a conflict.
OVERLAP_SHARE: Final = 0.3
# The grid cell of the overlap check (render pixels).
OVERLAP_CELL: Final = 8.0
# Characters that draw lines rather than text (a form's "____", a strike-through
# "-----", a dot leader): they take no part in the overlap check.
RULE_CHARACTERS: Final = frozenset(
    "_-." + "".join(map(chr, (*range(0x2010, 0x2016), 0x2026, 0x00B7)))
)
# Nested forms (XObjects) entered when switching text to render mode 3.
MAX_FORM_DEPTH: Final = 8
# Render mode that paints nothing.
INVISIBLE_MODE: Final = 3

type _Box = tuple[float, float, float, float]  # (left, top, right, bottom), render pixels


@dataclasses.dataclass(frozen=True, slots=True)
class PdfPage:
    """One page: its visible text, the characters shown and hidden, and whether OCR
    must read it (`reason` says why, or what was dropped)."""

    text: str
    shown: int
    hidden: int
    ocr: bool = False
    reason: str | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class PdfLayer:
    """The pages read (up to `MAX_PDF_TEXT_PAGES`) of a document with `page_count`."""

    pages: tuple[PdfPage, ...]
    page_count: int

    @property
    def text(self) -> str:
        return "\n\n".join(page.text for page in self.pages)

    @property
    def ocr_pages(self) -> tuple[int, ...]:
        """Indexes (from 0) of the pages OCR must read."""
        return tuple(index for index, page in enumerate(self.pages) if page.ocr)

    @property
    def hidden(self) -> int:
        return sum(page.hidden for page in self.pages)


type PdfOutcome = tuple[Literal["text", "pages"], PdfLayer] | tuple[Literal["corrupt"], str]


# ---------------------------------------------------------------------- the page


def _text_objects(page: pypdfium2.PdfPage) -> Iterator[object]:
    """Every text object of `page`, inside forms too (up to `MAX_FORM_DEPTH` deep)."""

    def walk(count: int, get: Callable[[int], object], depth: int) -> Iterator[object]:
        for index in range(count):
            obj = get(index)
            if not obj:
                continue
            kind = pdfium_c.FPDFPageObj_GetType(obj)
            if kind == pdfium_c.FPDF_PAGEOBJ_TEXT:
                yield obj
            elif kind == pdfium_c.FPDF_PAGEOBJ_FORM and depth < MAX_FORM_DEPTH:
                yield from walk(
                    pdfium_c.FPDFFormObj_CountObjects(obj),
                    functools.partial(pdfium_c.FPDFFormObj_GetObject, obj),
                    depth + 1,
                )

    raw = page.raw
    return walk(
        pdfium_c.FPDFPage_CountObjects(raw), functools.partial(pdfium_c.FPDFPage_GetObject, raw), 0
    )


def _render(page: pypdfium2.PdfPage) -> Image.Image:
    bitmap = page.render(scale=RENDER_SCALE, grayscale=True)
    try:
        image: Image.Image = bitmap.to_pil().convert("L")
        return image
    finally:
        bitmap.close()


def _ink_share(image: Image.Image) -> float:
    histogram = image.histogram()
    return sum(histogram[:CONTENT_INK_LEVEL]) / max(1, image.width * image.height)


@dataclasses.dataclass(frozen=True, slots=True)
class _Device:
    """Page coordinates -> pixels of a render (an affine map), and how many pixels a
    length of one page unit becomes."""

    origin: tuple[float, float]
    matrix: tuple[float, float, float, float]

    def __call__(self, x: float, y: float) -> tuple[float, float]:
        a, b, c, d = self.matrix
        return self.origin[0] + a * x + c * y, self.origin[1] + b * x + d * y

    @property
    def scale(self) -> float:
        a, b, c, d = self.matrix
        return math.sqrt(abs(a * d - b * c))


def _to_device(page: pypdfium2.PdfPage, size: tuple[int, int]) -> _Device:
    """Page coordinates -> pixels of a render of `size` (pdfium's own mapping, page
    rotation and box included), as an affine map from three mapped points."""

    def point(x: float, y: float) -> tuple[int, int]:
        dx, dy = ctypes.c_int(), ctypes.c_int()
        pdfium_c.FPDF_PageToDevice(
            page.raw, 0, 0, size[0], size[1], 0, x, y, ctypes.byref(dx), ctypes.byref(dy)
        )
        return dx.value, dy.value

    step = 1000.0
    (ox, oy), (xx, xy), (yx, yy) = point(0, 0), point(step, 0), point(0, step)
    matrix = ((xx - ox) / step, (xy - oy) / step, (yx - ox) / step, (yy - oy) / step)
    return _Device((ox, oy), matrix)


def _legible_size(textpage: object, index: int, scale: float) -> bool:
    """Whether a character's font size scaled by its matrix (and by `scale`, pixels per
    page unit) reaches `MIN_TEXT_HEIGHT` across its baseline and `MIN_TEXT_WIDTH` along
    it."""
    size = abs(float(pdfium_c.FPDFText_GetFontSize(textpage, index))) * scale
    matrix = pdfium_c.FS_MATRIX()
    if not pdfium_c.FPDFText_GetMatrix(textpage, index, ctypes.byref(matrix)):
        return size >= MIN_TEXT_HEIGHT
    a, b, c, d = (float(value) for value in (matrix.a, matrix.b, matrix.c, matrix.d))
    along = math.hypot(a, b)
    if along == 0:
        return False
    across = abs(a * d - b * c) / along
    return size * across >= MIN_TEXT_HEIGHT and size * along >= MIN_TEXT_WIDTH


def _char_box(textpage: object, index: int, device: _Device) -> _Box:
    left, right, bottom, top = (ctypes.c_double() for _ in range(4))
    pdfium_c.FPDFText_GetCharBox(
        textpage, index, *(ctypes.byref(value) for value in (left, right, bottom, top))
    )
    x0, y0 = device(left.value, top.value)
    x1, y1 = device(right.value, bottom.value)
    return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)


def _painted(diff: Image.Image, box: _Box) -> bool:
    """Whether `diff` has text ink in `box`, widened to whole pixels and by one."""
    left = max(0, int(box[0]) - 1)
    top = max(0, int(box[1]) - 1)
    right = min(diff.width, int(box[2]) + 2)
    bottom = min(diff.height, int(box[3]) + 2)
    return (
        right > left
        and bottom > top
        and diff.crop((left, top, right, bottom)).getbbox() is not None
    )


def _overlap(first: _Box, second: _Box) -> float:
    width = min(first[2], second[2]) - max(first[0], second[0])
    height = min(first[3], second[3]) - max(first[1], second[1])
    if width <= 0 or height <= 0:
        return 0.0
    smaller = min(
        (first[2] - first[0]) * (first[3] - first[1]),
        (second[2] - second[0]) * (second[3] - second[1]),
    )
    return width * height / smaller if smaller > 0 else 0.0


def _conflict(chars: list[tuple[_Box, str]], size: tuple[int, int]) -> bool:
    """Whether two visible characters of different text overlap (`OVERLAP_SHARE`), the
    `RULE_CHARACTERS` left out. Each box (clipped to the render of `size`) is indexed in
    every `OVERLAP_CELL` it covers, and compared once with each box already in those
    cells: a large glyph meets the small text anywhere on it."""
    cell = OVERLAP_CELL
    grid: dict[tuple[int, int], list[int]] = {}
    boxes: list[tuple[_Box, str]] = []
    for box, char in chars:
        if char in RULE_CHARACTERS:
            continue
        left, top = max(0.0, box[0]), max(0.0, box[1])
        right, bottom = min(float(size[0]), box[2]), min(float(size[1]), box[3])
        if right <= left or bottom <= top:
            continue
        clipped = (left, top, right, bottom)
        number = len(boxes)
        seen: set[int] = set()
        for column in range(int(left // cell), int(right // cell) + 1):
            for row in range(int(top // cell), int(bottom // cell) + 1):
                bucket = grid.setdefault((column, row), [])
                for other in bucket:
                    if other in seen:
                        continue
                    seen.add(other)
                    other_box, other_char = boxes[other]
                    if other_char != char and _overlap(clipped, other_box) >= OVERLAP_SHARE:
                        return True
                bucket.append(number)
        boxes.append((clipped, char))
    return False


def _tiny_word(word: list[tuple[int, _Box, str]]) -> bool:
    """Whether every letter and digit of a word has a glyph box under `MIN_GLYPH_BOX`
    in both directions (a word without any is never tiny)."""
    sizes = [max(box[2] - box[0], box[3] - box[1]) for _, box, char in word if char.isalnum()]
    return bool(sizes) and max(sizes) < MIN_GLYPH_BOX


def read_page(page: pypdfium2.PdfPage, blind: pypdfium2.PdfPage) -> PdfPage:
    """`page`, with `blind` the same page of a second copy of the document (its text
    objects are switched to render mode 3 here). See the module documentation."""
    textpage = page.get_textpage()
    try:
        shown_image = _render(page)
        count = textpage.count_chars()
        if count == 0:
            content = _ink_share(shown_image) > CONTENT_INK_SHARE
            return PdfPage("", 0, 0, ocr=content, reason="no text layer" if content else None)
        for obj in _text_objects(blind):
            pdfium_c.FPDFTextObj_SetTextRenderMode(obj, INVISIBLE_MODE)
        blind_image = _render(blind)
        diff = ImageChops.difference(shown_image, blind_image).point(
            lambda value: 255 if value > INK_DIFFERENCE else 0
        )
        device = _to_device(page, shown_image.size)
        raw = textpage.raw
        keep = [True] * count
        # The painted, legible characters, word by word (split at whitespace and at the
        # line breaks pdfium adds): `(index, box, character)`.
        words: list[list[tuple[int, _Box, str]]] = [[]]
        for index in range(count):
            char = chr(pdfium_c.FPDFText_GetUnicode(raw, index) or 0x20)
            if char.isspace() or pdfium_c.FPDFText_IsGenerated(raw, index) == 1:
                if words[-1]:
                    words.append([])
                continue
            box = _char_box(raw, index, device)
            if _painted(diff, box) and _legible_size(raw, index, device.scale):
                words[-1].append((index, box, char))
            else:
                keep[index] = False
        visible: list[tuple[_Box, str]] = []
        for word in words:
            if _tiny_word(word):
                for index, _, _ in word:
                    keep[index] = False
            else:
                visible.extend((box, char) for _, box, char in word)
        text = _kept_text(textpage, keep)
        shown = len(visible)
        hidden = keep.count(False)
        content = _ink_share(blind_image) > CONTENT_INK_SHARE
        if _conflict(visible, shown_image.size):
            return PdfPage("", shown, hidden, ocr=True, reason="text laid over other text")
        if content and shown < MIN_PAGE_TEXT_CHARS:
            return PdfPage(text, shown, hidden, ocr=True, reason="a scan: little visible text")
        if content and hidden > shown:
            return PdfPage(text, shown, hidden, ocr=True, reason="a scan: mostly invisible text")
        reason = f"{hidden} invisible characters dropped" if hidden else None
        return PdfPage(text, shown, hidden, reason=reason)
    finally:
        textpage.close()


def _kept_text(textpage: pypdfium2.PdfTextPage, keep: list[bool]) -> str:
    """The text of the kept characters, read in runs (pdfium's text of a range keeps
    its line breaks and soft hyphens as `get_text_range` gives them)."""
    if all(keep):
        return str(textpage.get_text_range())
    parts: list[str] = []
    start: int | None = None
    for index, kept in enumerate([*keep, False]):
        if kept and start is None:
            start = index
        elif not kept and start is not None:
            parts.append(str(textpage.get_text_range(start, index - start)))
            start = None
    return "".join(parts)


# ------------------------------------------------------------------ the document


def read_pdf(data: bytes) -> PdfOutcome:
    """The visible text layer of every page (up to `MAX_PDF_TEXT_PAGES`), pages
    separated by a blank line: `("text", PdfLayer)` when no page needs OCR, `("pages",
    PdfLayer)` when some do, or `("corrupt", reason)` when pdfium refuses the file or
    one of its pages. For `run_isolated`."""
    try:
        document = pypdfium2.PdfDocument(data)
        blind = pypdfium2.PdfDocument(data)
    except pypdfium2.PdfiumError as error:
        return "corrupt", f"PDF cannot be opened: {error}"
    pages: list[PdfPage] = []
    try:
        page_count = len(document)
        for index in range(min(page_count, MAX_PDF_TEXT_PAGES)):
            page, blind_page = document[index], blind[index]
            try:
                pages.append(read_page(page, blind_page))
            finally:
                blind_page.close()
                page.close()
    except pypdfium2.PdfiumError as error:
        return "corrupt", f"PDF page {len(pages) + 1} cannot be read: {error}"
    finally:
        blind.close()
        document.close()
    layer = PdfLayer(tuple(pages), page_count)
    if layer.ocr_pages:
        return "pages", layer
    return "text", layer


def pdf_text(data: bytes) -> tuple[str, str]:
    """`read_pdf` as text only: `("text", visible text)`, the pages that need OCR left
    unread, or `("corrupt", reason)`. For `run_isolated`."""
    outcome, value = read_pdf(data)
    if isinstance(value, PdfLayer):
        return "text", value.text
    return outcome, value
