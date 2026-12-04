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
2. A character must be legible by its size: its font size scaled by its matrix (text
   matrix, `Tz`, the CTM and form matrices, and the render's own scale) is at least
   `MIN_TEXT_HEIGHT` across the baseline and `MIN_TEXT_WIDTH` along it, and a letter or
   digit has a glyph box (`FPDFText_GetCharBox`, mapped to the render) of at least
   `MIN_GLYPH_BOX`. A 4 pt footer is legible; 1-3 pt text, 10 pt text squashed to a
   hairline (`1 0 0 0.03 Tm`) or into itself (`18 Tz`), or a glyph a font draws tiny,
   is not.
3. Visible characters of different text whose boxes overlap (by `OVERLAP_SHARE` of the
   smaller box) are a conflict: invisible text laid over visible text would otherwise
   pass as visible, because the visible text under it changes the same pixels. Each box
   is indexed in every grid cell it covers, so small text on the stem of a large glyph
   is compared with that glyph. A rule character (`RULE_CHARACTERS`: underscores,
   hyphens, dashes, dots and ellipses draw a form's `____`, a strike-through `-----`, a
   dot leader) overlapping another is no conflict by itself: step 4 judges the
   character on it.
4. A character is visible when it holds its own ink: pixels that differ by more than
   `INK_DIFFERENCE` between the renders, in its box and the ring of one pixel around it
   (a hinted glyph lies up to a pixel off its box), on at least `MIN_INK_SHARE` of its
   box's area, not counting the ink that belongs to the characters of different text
   near it: every pixel near a rule character or a character on another line (by the
   baseline origins, `SAME_LINE_SHARE`), and the pixels wholly inside the box of a
   neighbour on the same line. Typed text has strokes of its own; invisible text laid
   on a rule, or placed just above or below a visible line, only borrows its
   neighbours' ink, and a glyph clipped or covered down to a strip, or drawn as a dot
   inside a full-size box, has too little. Invisible characters are dropped;
   whitespace and the line breaks pdfium adds are kept.
5. A page needs OCR (`PdfPage.ocr`) when its non-text content holds ink (more than
   `CONTENT_INK_SHARE` of the render without text darker than `CONTENT_INK_LEVEL`: a
   scan) and it shows little text of its own (fewer than `MIN_PAGE_TEXT_CHARS` visible
   characters) or mostly invisible text (a searchable scan), and always on a conflict
   (its text layer is then dropped altogether).

Known limit: all of this trusts the font's account of its glyphs. A font whose
ToUnicode map or glyph boxes lie (a glyph drawn as "1" but mapped to "7", a box far from
the ink) can still put text in the source text that differs from what the page shows;
only reading the page by OCR and comparing would catch that. Light text (grey 0.85 on
white) differs enough from white to count as ink.

The functions are blocking and meant for a child process
(`pipeline.isolation.run_isolated`): `pdf_text` returns its expected failure as a value.
"""

import ctypes
import dataclasses
import functools
import math
from collections.abc import Callable, Iterable, Iterator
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
MIN_TEXT_WIDTH: Final = 3.0
# A letter or digit whose glyph box is smaller than this (render pixels) in both
# directions is not legible either, whatever its font size says.
MIN_GLYPH_BOX: Final = 1.5
# A visible character holds ink in at least this share of its own box's pixels, outside
# the boxes of the characters of different text it touches: a glyph clipped or covered
# down to a strip, a glyph drawn as a dot inside a full-size box, or invisible text that
# only borrows the ink of a neighbouring line or of a rule under it has less.
MIN_INK_SHARE: Final = 0.3
# Two characters whose baseline origins lie within this share of the smaller font size
# of each other (across the baseline) stand on one line.
SAME_LINE_SHARE: Final = 0.25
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
# "-----", a dot leader): overlapping one is no conflict by itself; the character on it
# is judged by its own ink outside the rule (`MIN_INK_SHARE`).
RULE_CHARACTERS: Final = frozenset(
    "_-." + "".join(map(chr, (*range(0x2010, 0x2016), 0x2026, 0x00B7)))
)
# Nested forms (XObjects) entered when switching text to render mode 3.
MAX_FORM_DEPTH: Final = 8
# Render mode that paints nothing.
INVISIBLE_MODE: Final = 3

type _Box = tuple[float, float, float, float]  # (left, top, right, bottom), render pixels
type _Pixels = tuple[int, int, int, int]  # the same, whole pixels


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


@dataclasses.dataclass(frozen=True, slots=True)
class _Metrics:
    """A character's font size scaled by its matrix and the render (pixels), across its
    baseline and along it; its baseline origin, and the unit vector across the baseline
    (render pixels)."""

    across: float
    along: float
    origin: tuple[float, float]
    up: tuple[float, float]

    @property
    def legible(self) -> bool:
        return self.across >= MIN_TEXT_HEIGHT and self.along >= MIN_TEXT_WIDTH


def _metrics(textpage: object, index: int, device: _Device) -> _Metrics:
    size = abs(float(pdfium_c.FPDFText_GetFontSize(textpage, index))) * device.scale
    x, y = ctypes.c_double(), ctypes.c_double()
    pdfium_c.FPDFText_GetCharOrigin(textpage, index, ctypes.byref(x), ctypes.byref(y))
    origin = device(x.value, y.value)
    matrix = pdfium_c.FS_MATRIX()
    a, b, c, d = 1.0, 0.0, 0.0, 1.0
    if pdfium_c.FPDFText_GetMatrix(textpage, index, ctypes.byref(matrix)):
        a, b, c, d = (float(value) for value in (matrix.a, matrix.b, matrix.c, matrix.d))
    along = math.hypot(a, b)
    if along == 0:
        return _Metrics(0.0, 0.0, origin, (0.0, 1.0))
    # Across the baseline in page space, then in the render.
    da, db, dc, dd = device.matrix
    ux, uy = -b / along, a / along
    vx, vy = da * ux + dc * uy, db * ux + dd * uy
    norm = math.hypot(vx, vy) or 1.0
    across = abs(a * d - b * c) / along
    return _Metrics(size * across, size * along, origin, (vx / norm, vy / norm))


def _char_box(textpage: object, index: int, device: _Device) -> _Box:
    left, right, bottom, top = (ctypes.c_double() for _ in range(4))
    pdfium_c.FPDFText_GetCharBox(
        textpage, index, *(ctypes.byref(value) for value in (left, right, bottom, top))
    )
    x0, y0 = device(left.value, top.value)
    x1, y1 = device(right.value, bottom.value)
    return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)


def _pixels(box: _Box, size: tuple[int, int]) -> _Pixels | None:
    """The whole pixels a box touches, within a render of `size` (None: none)."""
    left, top = max(0, math.floor(box[0])), max(0, math.floor(box[1]))
    right, bottom = min(size[0], math.ceil(box[2])), min(size[1], math.ceil(box[3]))
    right, bottom = max(right, left + 1), max(bottom, top + 1)
    if left >= size[0] or top >= size[1] or right <= 0 or bottom <= 0:
        return None
    return left, top, right, bottom


def _ink(diff: Image.Image, pixels: _Pixels, masks: Iterable[_Pixels] = ()) -> int:
    """How many text-ink pixels of `diff` lie in `pixels`, outside every one of `masks`
    (pixels beyond the render hold none)."""
    left, top, right, bottom = pixels
    crop = diff.crop(pixels)
    for mask in masks:
        low_x, low_y = max(left, mask[0]), max(top, mask[1])
        high_x, high_y = min(right, mask[2]), min(bottom, mask[3])
        if high_x > low_x and high_y > low_y:
            crop.paste(0, (low_x - left, low_y - top, high_x - left, high_y - top))
    return crop.histogram()[255]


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


@dataclasses.dataclass(frozen=True, slots=True)
class _Char:
    """A character that paints ink in its own box and is legible by its size."""

    index: int
    box: _Box
    pixels: _Pixels
    char: str
    metrics: _Metrics


def _near(first: _Pixels, second: _Pixels) -> bool:
    """Whether two pixel boxes, each with its ring, overlap."""
    return (
        min(first[2], second[2]) - max(first[0], second[0]) > -2
        and min(first[3], second[3]) - max(first[1], second[1]) > -2
    )


def _touching(chars: list[_Char]) -> list[list[int]]:
    """Per character, the others of different text near it (their pixels, each with its
    ring, overlap). Each box is indexed in every `OVERLAP_CELL` its ring covers, and
    compared once with each box already in those cells: a large glyph meets the small
    text anywhere on it."""
    cell = OVERLAP_CELL
    grid: dict[tuple[int, int], list[int]] = {}
    touching: list[list[int]] = [[] for _ in chars]
    for number, char in enumerate(chars):
        left, top, right, bottom = _widened(char.pixels)
        seen: set[int] = set()
        for column in range(int(left // cell), int((right - 1) // cell) + 1):
            for row in range(int(top // cell), int((bottom - 1) // cell) + 1):
                bucket = grid.setdefault((column, row), [])
                for other in bucket:
                    if other in seen:
                        continue
                    seen.add(other)
                    near = chars[other]
                    if near.char != char.char and _near(char.pixels, near.pixels):
                        touching[number].append(other)
                        touching[other].append(number)
                bucket.append(number)
    return touching


def _conflict(chars: list[_Char], touching: list[list[int]]) -> bool:
    """Whether two characters of different text overlap by `OVERLAP_SHARE` of the
    smaller box, neither of them a rule character (`RULE_CHARACTERS`: those are judged
    by their neighbours' own ink instead, see `_exclusive_ink_share`)."""
    return any(
        _overlap(char.box, chars[other].box) >= OVERLAP_SHARE
        for number, char in enumerate(chars)
        if char.char not in RULE_CHARACTERS
        for other in touching[number]
        if chars[other].char not in RULE_CHARACTERS
    )


def _inner_pixels(box: _Box) -> _Pixels:
    """The whole pixels that lie inside a box (possibly none)."""
    return math.ceil(box[0]), math.ceil(box[1]), math.floor(box[2]), math.floor(box[3])


def _widened(pixels: _Pixels) -> _Pixels:
    """`pixels` and the ring of pixels around them."""
    return pixels[0] - 1, pixels[1] - 1, pixels[2] + 1, pixels[3] + 1


def _same_line(first: _Char, second: _Char) -> bool:
    """Whether two characters stand on one baseline: their origins lie within
    `SAME_LINE_SHARE` of the smaller font size of each other across the baseline."""
    one, two = first.metrics, second.metrics
    dx, dy = two.origin[0] - one.origin[0], two.origin[1] - one.origin[1]
    offset = abs(dx * one.up[0] + dy * one.up[1])
    return offset <= SAME_LINE_SHARE * min(one.across, two.across)


def _exclusive_ink_share(diff: Image.Image, char: _Char, others: Iterable[_Char]) -> float:
    """A character's ink outside the characters of different text near it (the strokes
    only it can have drawn), per unit of its box area (at least one pixel). Its own
    pixels and the ring around them count (a hinted glyph lies up to a pixel off its
    box), except what is a neighbour's: every pixel near a rule character or a character
    on another line (a line just above or below shares the ring), and the pixels wholly
    inside the box of a neighbour on the same line (neighbouring glyphs share the pixels
    on their common edge)."""
    box = char.box
    masks = (
        _widened(other.pixels)
        if other.char in RULE_CHARACTERS or not _same_line(char, other)
        else _inner_pixels(other.box)
        for other in others
    )
    ink = _ink(diff, _widened(char.pixels), masks)
    return ink / max(1.0, (box[2] - box[0]) * (box[3] - box[1]))


def _legible_glyph(char: str, box: _Box) -> bool:
    """A letter or digit whose glyph box is under `MIN_GLYPH_BOX` in both directions is
    too small to read, whatever its font size says."""
    return not char.isalnum() or max(box[2] - box[0], box[3] - box[1]) >= MIN_GLYPH_BOX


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
        # The characters that paint ink in their own box and are legible by size.
        painted: list[_Char] = []
        for index in range(count):
            char = chr(pdfium_c.FPDFText_GetUnicode(raw, index) or 0x20)
            if char.isspace() or pdfium_c.FPDFText_IsGenerated(raw, index) == 1:
                continue
            box = _char_box(raw, index, device)
            pixels = _pixels(box, diff.size)
            metrics = _metrics(raw, index, device)
            if (
                pixels is not None
                and metrics.legible
                and _legible_glyph(char, box)
                and _ink(diff, _widened(pixels))
            ):
                painted.append(_Char(index, box, pixels, char, metrics))
            else:
                keep[index] = False
        touching = _touching(painted)
        conflict = _conflict(painted, touching)
        shown = 0
        for number, glyph in enumerate(painted):
            others = (painted[other] for other in touching[number])
            if _exclusive_ink_share(diff, glyph, others) >= MIN_INK_SHARE:
                shown += 1
            else:
                keep[glyph.index] = False
        text = _kept_text(textpage, keep)
        hidden = keep.count(False)
        content = _ink_share(blind_image) > CONTENT_INK_SHARE
        if conflict:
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
