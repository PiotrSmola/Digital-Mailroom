"""The text layer of a PDF as a reader sees it, and the pages OCR must read (pdfium).

A text layer can hold text nobody sees: drawn invisibly (render mode 3, the OCR layer of
a searchable scan), in white or fully transparent, in a 0.05 pt font, clipped away,
covered by an image or a rectangle, in an optional-content layer that is off, outside
the visible page. Such text must not reach the source text: grounding would then confirm
values a person never sees on the page. So visibility is decided from pixels, per page
and per character:

1. The page is rendered twice at `RENDER_SCALE` (72 dpi): as it is, and from a second
   copy of the document whose text objects (in forms too) are all set to render mode 3.
   pdfium renders the effective page box (the CropBox within the MediaBox), honours
   optional content, clipping, transparency and annotations, so the two renders differ
   exactly where text paints visible pixels.
2. A character is visible when its box (`FPDFText_GetCharBox`, mapped to the render)
   holds pixels that differ by more than `INK_DIFFERENCE`. Invisible characters are
   dropped; whitespace and the line breaks pdfium adds are kept.
3. Visible characters of different text that overlap (by `OVERLAP_SHARE` of the smaller
   box) are a conflict: invisible text laid exactly over visible text would otherwise
   pass as visible, because the visible text under it changes the same pixels.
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
from collections.abc import Callable, Iterator
from typing import Final, Literal

import pypdfium2
import pypdfium2.raw as pdfium_c
from PIL import Image, ImageChops

# Text is read from at most this many pages (an invoice has one or two).
MAX_PDF_TEXT_PAGES: Final = 50
# The render that decides visibility: 72 dpi (a 4 pt footer still paints pixels, a
# 0.05 pt font does not).
RENDER_SCALE: Final = 1.0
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


type PdfOutcome = (
    tuple[Literal["text"], str] | tuple[Literal["pages"], PdfLayer] | tuple[Literal["corrupt"], str]
)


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


def _to_device(
    page: pypdfium2.PdfPage, size: tuple[int, int]
) -> Callable[[float, float], tuple[float, float]]:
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
    a, b = (xx - ox) / step, (xy - oy) / step
    c, d = (yx - ox) / step, (yy - oy) / step
    return lambda x, y: (ox + a * x + c * y, oy + b * x + d * y)


def _char_box(
    textpage: object, index: int, device: Callable[[float, float], tuple[float, float]]
) -> _Box:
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


def _conflict(chars: list[tuple[_Box, str]]) -> bool:
    """Whether two visible characters of different text overlap (`OVERLAP_SHARE`)."""
    cell = 8.0
    grid: dict[tuple[int, int], list[tuple[_Box, str]]] = {}
    for box, char in chars:
        if box[2] - box[0] <= 0 or box[3] - box[1] <= 0:
            continue
        cx, cy = int((box[0] + box[2]) / 2 // cell), int((box[1] + box[3]) / 2 // cell)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for other, other_char in grid.get((cx + dx, cy + dy), ()):
                    if other_char != char and _overlap(box, other) >= OVERLAP_SHARE:
                        return True
        grid.setdefault((cx, cy), []).append((box, char))
    return False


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
        visible: list[tuple[_Box, str]] = []
        hidden = 0
        for index in range(count):
            char = chr(pdfium_c.FPDFText_GetUnicode(raw, index) or 0x20)
            if char.isspace() or pdfium_c.FPDFText_IsGenerated(raw, index) == 1:
                continue
            box = _char_box(raw, index, device)
            if _painted(diff, box):
                visible.append((box, char))
            else:
                keep[index] = False
                hidden += 1
        text = _kept_text(textpage, keep)
        shown = len(visible)
        content = _ink_share(blind_image) > CONTENT_INK_SHARE
        if _conflict(visible):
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
    separated by a blank line: `("text", text)` when no page needs OCR, `("pages",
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
    return "text", layer.text


def pdf_text(data: bytes) -> tuple[str, str]:
    """`read_pdf` as text only: `("text", visible text)`, the pages that need OCR left
    unread, or `("corrupt", reason)`. For `run_isolated`."""
    outcome, value = read_pdf(data)
    if isinstance(value, PdfLayer):
        return "text", value.text
    return outcome, value
