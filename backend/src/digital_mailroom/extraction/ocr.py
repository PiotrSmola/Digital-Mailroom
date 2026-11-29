"""OCR of photos and scanned pages with Tesseract (`-l pol` by default; `OCR_LANGUAGE`), the
grounding source of images (`extraction.grounding`).

Tesseract runs as its command-line program (TSV output: words with boxes and
confidences), never as a library in the worker. The functions here are blocking and meant
for a child process (`pipeline.isolation.run_isolated`): `ocr_image(data)` and
`ocr_pdf_pages(data)` return their expected failures as values, and every `tesseract`
call has its own timeout and dies with the child (Linux `PR_SET_PDEATHSIG`), so a killed
child leaves nothing behind. Given a `budget`, a job shares it across its pages and
`tesseract` calls, so it reports its own timeout before the caller has to kill it.

Reading a page (`ocr_page`) takes two readings, joined by a blank line:

1. Preparation (Pillow only): EXIF orientation, grey scale, scaled so the page is about
   300 dpi wide, the paper evened out (divided by its blurred background, which removes
   uneven light, vignetting and the grey fill of table headers), and straightened (the
   angle whose row projection of the ink is sharpest, within +/-`MAX_SKEW_DEGREES`; the
   margins, where a photo shows the sheet's edges and the desk, are left out).
2. Ruling lines: the light grey rules are found by opening a light threshold of the
   page with horizontal and vertical lines; runs as thick as letters are not rules (a
   word smudged by blur and noise would be one). Clusters of rules with at least two
   horizontal and two vertical lines are tables. Inside a table every rule is painted
   white, so cell borders no longer merge with digits (`|300,00|` read as `1300,00`);
   outside only long lines (separators) are.
3. The prepared reading: the page without its tables with `--psm 3` (automatic
   layout), every table on its own with `--psm 6` (one uniform block: a row is read
   left to right, so a line's name, quantity and amounts stay on one text line). Blocks
   in reading order (top to bottom), lines joined by newlines, blocks by blank lines.
4. The plain reading: the grey original with `--psm 6`. Preparation helps most pages
   but not all (a very noisy photo can read better as it is); the grounding only needs
   a value to be in either reading, and the language model sees the image itself, so
   the second reading costs about a second and recovers many table values.

Measured on 60 generated invoices (two seeds, `--image-profiles scan,phone,phone_hard`),
line net values / VAT-summary amounts printed exactly in the text, plain `--psm 3` on the
original image before, this module after: 114/169 -> 158/169 and 270/326 -> 321/326;
values grounded (`extraction.grounding`) in the line table 624/1183 -> 1097/1183. About
four seconds per page on one CPU core.
"""

import contextlib
import ctypes
import dataclasses
import io
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from typing import Final, Literal

import pypdfium2
from PIL import Image, ImageChops, ImageFilter, ImageMath, ImageOps

# Tesseract language model when the caller names none (the pipeline passes OCR_LANGUAGE,
# `config.Settings.ocr_language`); `pol` also reads the ASCII parts of an invoice.
DEFAULT_LANGUAGE: Final = "pol"
TESSERACT: Final = "tesseract"
# Page modes: automatic layout for the page, a uniform block for a table.
PSM_PAGE: Final = 3
PSM_TABLE: Final = 6
# The resolution pages are read at: A4 width at 300 dpi.
TARGET_DPI: Final = 300
A4_WIDTH_INCHES: Final = 8.27
# Larger images are refused before decoding (a decompression bomb), smaller ones are
# not worth reading.
MAX_IMAGE_PIXELS: Final = 60_000_000
MIN_IMAGE_SIDE: Final = 32
# The longest side a page is scaled to (memory and time stay bounded).
MAX_PAGE_SIDE: Final = 4200
# Pages of a scanned PDF that are read when the caller names no limit (the pipeline
# passes OCR_MAX_PDF_PAGES, `config.Settings.ocr_max_pdf_pages`).
DEFAULT_MAX_PDF_PAGES: Final = 3
# Skew search: +/- this many degrees, coarse then fine steps.
MAX_SKEW_DEGREES: Final = 5.0
# Seconds one `tesseract` call may take (a page reading takes one to three seconds), or
# less when the job's `budget` has less left. The whole job is also bounded by the
# `run_isolated` time limit of its caller.
TESSERACT_TIMEOUT_SECONDS: Final = 30.0
# Ink: darker than this on the evened page (0 = black, 255 = paper).
INK_THRESHOLD: Final = 170
# Table rules: printed thin and grey, lighter than the text after evening.
RULE_THRESHOLD: Final = 222
# A rule is thinner than this (pixels at 300 dpi, after thickening by two).
MAX_RULE_THICKNESS: Final = 12


@dataclasses.dataclass(frozen=True, slots=True)
class OcrWord:
    """One word Tesseract read; the box in pixels of the prepared page."""

    text: str
    left: int
    top: int
    width: int
    height: int
    confidence: float  # 0..100
    page: int = 1
    # 1: the prepared page (boxes in its pixels); 2: the plain second reading (boxes in
    # the pixels of the original image or rendered page).
    reading: int = 1


@dataclasses.dataclass(frozen=True, slots=True)
class OcrResult:
    """`pages` read of the `pages_total` asked for; `page_texts` the text of each page
    read, by page number (from 1), for a caller that merges them with other text."""

    text: str
    words: tuple[OcrWord, ...] = ()
    pages: int = 1
    pages_total: int = 1
    page_texts: tuple[tuple[int, str], ...] = ()

    @property
    def complete(self) -> bool:
        return self.pages >= self.pages_total


# `corrupt`: the bytes cannot be decoded; `unreadable`: a valid image OCR does not read
# (too large or too small); `timeout`: a `tesseract` call ran out of time.
type OcrOutcome = (
    tuple[Literal["ok"], OcrResult] | tuple[Literal["corrupt", "unreadable", "timeout"], str]
)


class _Timeout(Exception):
    pass


# ------------------------------------------------------------------------- tesseract


def _die_with_parent() -> None:  # pragma: no cover - runs in the forked tesseract
    """Linux: SIGKILL this process when its parent (the isolated child) dies."""
    with contextlib.suppress(Exception):
        libc = ctypes.CDLL(None, use_errno=True)
        pr_set_pdeathsig = 1
        libc.prctl(pr_set_pdeathsig, signal.SIGKILL)


@dataclasses.dataclass(frozen=True, slots=True)
class _Line:
    """A text line of one Tesseract pass, with the block it belongs to."""

    block: tuple[int, int]  # (pass number, block number)
    top: int
    left: int
    words: tuple[OcrWord, ...]

    @property
    def text(self) -> str:
        return " ".join(word.text for word in self.words)


def _png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", compress_level=1)
    return buffer.getvalue()


def run_tesseract(
    image: Image.Image,
    *,
    psm: int,
    timeout: float = TESSERACT_TIMEOUT_SECONDS,
    offset: tuple[int, int] = (0, 0),
    pass_number: int = 0,
    page: int = 1,
    reading: int = 1,
    language: str = DEFAULT_LANGUAGE,
) -> list[_Line]:
    """Read `image` with Tesseract (`psm` page mode, `language` models), as lines with
    their words; boxes shifted by `offset`. Raises `_Timeout` after `timeout` seconds."""
    command = [
        TESSERACT,
        "stdin",
        "stdout",
        "-l",
        language,
        "--psm",
        str(psm),
        "--dpi",
        str(TARGET_DPI),
        "tsv",
    ]
    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
    try:
        completed = subprocess.run(  # noqa: S603 - fixed command, image on stdin
            command,
            input=_png(image),
            capture_output=True,
            timeout=timeout,
            env=env,
            check=False,
            preexec_fn=_die_with_parent if sys.platform == "linux" else None,
        )
    except subprocess.TimeoutExpired:
        raise _Timeout(f"tesseract took longer than {timeout:g} s") from None
    if completed.returncode != 0:
        message = completed.stderr.decode("utf-8", "replace").strip()[-300:]
        raise RuntimeError(f"tesseract failed ({completed.returncode}): {message}")
    tsv = completed.stdout.decode("utf-8", "replace")
    return parse_tsv(tsv, offset, pass_number, page, reading)


def parse_tsv(
    tsv: str,
    offset: tuple[int, int] = (0, 0),
    pass_number: int = 0,
    page: int = 1,
    reading: int = 1,
) -> list[_Line]:
    """Tesseract TSV -> lines of words (level 5 rows with text), in Tesseract's order."""
    lines: dict[tuple[int, int, int], list[OcrWord]] = {}
    for row in tsv.splitlines()[1:]:
        cells = row.split("\t")
        if len(cells) != 12 or cells[0] != "5":
            continue
        text = cells[11].strip()
        if not text:
            continue
        try:
            block, paragraph, line = int(cells[2]), int(cells[3]), int(cells[4])
            left, top, width, height = (int(value) for value in cells[6:10])
            confidence = float(cells[10])
        except ValueError:
            continue
        word = OcrWord(
            text, left + offset[0], top + offset[1], width, height, confidence, page, reading
        )
        lines.setdefault((block, paragraph, line), []).append(word)
    return [
        _Line(
            block=(pass_number, key[0]),
            top=min(word.top for word in words),
            left=min(word.left for word in words),
            words=tuple(words),
        )
        for key, words in lines.items()
    ]


def lines_to_text(lines: Iterable[_Line]) -> str:
    """Blocks in reading order (by their top, then left edge), lines joined by newlines,
    blocks separated by a blank line."""
    blocks: dict[tuple[int, int], list[_Line]] = {}
    for line in lines:
        blocks.setdefault(line.block, []).append(line)
    ordered = sorted(
        blocks.values(),
        key=lambda block: (min(line.top for line in block), min(line.left for line in block)),
    )
    return "\n\n".join("\n".join(line.text for line in block) for block in ordered)


# ----------------------------------------------------------------------- preparation


def _shifted(image: Image.Image, dx: int, dy: int, fill: int) -> Image.Image:
    """`image` moved by (dx, dy), the uncovered edge filled with `fill`."""
    width, height = image.size
    out = Image.new(image.mode, image.size, fill)
    box = (max(0, -dx), max(0, -dy), width - max(0, dx), height - max(0, dy))
    if box[2] > box[0] and box[3] > box[1]:
        out.paste(image.crop(box), (max(0, dx), max(0, dy)))
    return out


def _run_filter(
    image: Image.Image, length: int, horizontal: bool, combine: Callable[..., Image.Image]
) -> Image.Image:
    """Running min (`ImageChops.darker`) or max (`lighter`) over `length` pixels along
    one axis, by doubling: log2(length) whole-image operations. The window extends to
    the right (down) for the min and to the left (up) for the max, so min then max is an
    opening with a `length`-pixel line."""
    fill = 0
    sign = -1 if combine is ImageChops.darker else 1
    result, span = image, 1
    while span < length:
        step = min(span, length - span)
        dx, dy = (sign * step, 0) if horizontal else (0, sign * step)
        result = combine(result, _shifted(result, dx, dy, fill))
        span += step
    return result


def line_mask(ink: Image.Image, length: int, horizontal: bool) -> Image.Image:
    """The ink (255) of `ink` that lies on straight runs of at least `length` pixels."""
    eroded = _run_filter(ink, length, horizontal, ImageChops.darker)
    return _run_filter(eroded, length, horizontal, ImageChops.lighter)


def thin_lines(ink: Image.Image, length: int, horizontal: bool) -> Image.Image:
    """Ruling lines in `ink`: runs of at least `length` pixels along the axis (the ink
    thickened by a pixel each way across it, so a slightly tilted rule stays one run)
    that are thin across it. A word smudged into a bar by blur and noise is a long run
    too, but as thick as its letters: anything `MAX_RULE_THICKNESS` or thicker is not a
    rule, so it is not erased."""
    thick = _run_filter(ink, 3, not horizontal, ImageChops.lighter)
    runs = line_mask(thick, length, horizontal)
    bars = line_mask(runs, MAX_RULE_THICKNESS, not horizontal)
    return ImageChops.subtract(runs, bars.filter(ImageFilter.MaxFilter(3)))


def _projection(image: Image.Image, horizontal: bool) -> list[float]:
    """Mean value per row (`horizontal`) or per column."""
    width, height = image.size
    size = (1, height) if horizontal else (width, 1)
    squeezed = image.resize(size, Image.Resampling.BOX)
    return [float(value) for value in squeezed.convert("L").tobytes()]


def _sharpness(ink: Image.Image, angle: float) -> float:
    # NEAREST at every angle: interpolation would blur all angles but 0 and bias to it.
    rotated = ink.rotate(angle, resample=Image.Resampling.NEAREST, fillcolor=0)
    rows = _projection(rotated, horizontal=True)
    mean = sum(rows) / len(rows)
    return sum((value - mean) ** 2 for value in rows)


def estimate_skew(ink: Image.Image) -> float:
    """Degrees (counter-clockwise) that straighten the text lines of `ink` (255 = ink):
    the angle whose row projection is sharpest, coarse 0.5 degree steps then 0.1. The
    margins are left out: the edges of a photographed sheet and the desk are not text."""
    width, height = ink.size
    small = ink.crop((width // 8, height // 10, width - width // 8, height - height // 10))
    small.thumbnail((900, 900), Image.Resampling.BOX)
    steps = int(MAX_SKEW_DEGREES * 2)
    coarse = [step * 0.5 for step in range(-steps, steps + 1)]
    best = max(coarse, key=lambda angle: _sharpness(small, angle))
    fine = [best + step * 0.1 for step in range(-4, 5)]
    return max(fine, key=lambda angle: _sharpness(small, angle))


def even_out(gray: Image.Image) -> Image.Image:
    """Divide the page by its background (the paper without the ink: a maximum filter,
    then a blur), so shading, vignetting and tinted paper become plain white."""
    small = gray.copy()
    small.thumbnail((max(1, gray.width // 4), max(1, gray.height // 4)), Image.Resampling.BOX)
    background = small.filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.BoxBlur(12))
    background = background.resize(gray.size, Image.Resampling.BILINEAR)
    evened = ImageMath.lambda_eval(
        lambda args: args["convert"](
            args["min"](args["a"] * 255 / args["max"](args["b"], 1), 255), "L"
        ),
        a=gray,
        b=background,
    )
    if not isinstance(evened, Image.Image):  # pragma: no cover - ImageMath returns images
        raise TypeError("ImageMath did not return an image")
    return evened


def ink_of(gray: Image.Image, threshold: int = INK_THRESHOLD) -> Image.Image:
    """255 where `gray` is ink, 0 for paper."""
    return gray.point(lambda value: 255 if value < threshold else 0)


@dataclasses.dataclass(frozen=True, slots=True)
class PreparedPage:
    image: Image.Image  # evened, straightened grey page, ruling lines removed
    tables: tuple[tuple[int, int, int, int], ...]  # boxes (left, top, right, bottom)
    skew: float


def _scale_for(image: Image.Image) -> float:
    """Factor that makes the page about `TARGET_DPI` across an A4 width (photos include
    some desk: the page is assumed to fill most of the frame), capped by
    `MAX_PAGE_SIDE`."""
    target_width = TARGET_DPI * A4_WIDTH_INCHES
    scale = target_width / image.width
    longest = max(image.size) * scale
    if longest > MAX_PAGE_SIDE:
        scale *= MAX_PAGE_SIDE / longest
    return scale


def _components(mask: Image.Image) -> list[tuple[int, int, int, int]]:
    """Bounding boxes of the 8-connected ink (non-zero) regions of a small `L` mask."""
    width, height = mask.size
    pixels = mask.tobytes()
    seen = bytearray(width * height)
    boxes = []
    for start in range(width * height):
        if not pixels[start] or seen[start]:
            continue
        seen[start] = 1
        stack = [start]
        left, top, right, bottom = width, height, 0, 0
        while stack:
            index = stack.pop()
            cy, cx = divmod(index, width)
            left, top = min(left, cx), min(top, cy)
            right, bottom = max(right, cx), max(bottom, cy)
            for ny in range(max(0, cy - 1), min(height, cy + 2)):
                for nx in range(max(0, cx - 1), min(width, cx + 2)):
                    neighbour = ny * width + nx
                    if pixels[neighbour] and not seen[neighbour]:
                        seen[neighbour] = 1
                        stack.append(neighbour)
        boxes.append((left, top, right + 1, bottom + 1))
    return boxes


def find_tables(
    horizontal: Image.Image, vertical: Image.Image
) -> tuple[tuple[int, int, int, int], ...]:
    """Boxes of the ruled tables: clusters of rules with at least two horizontal lines
    across much of their width and two vertical lines down much of their height. A lone
    separator line is not a table, nor the edge of a photographed sheet (a box around
    most of the page)."""
    factor = 8
    width, height = horizontal.size
    small_size = (max(1, width // factor), max(1, height // factor))

    def shrink(mask: Image.Image) -> Image.Image:
        return mask.resize(small_size, Image.Resampling.BOX).point(lambda v: 255 if v > 8 else 0)

    small_h, small_v = shrink(horizontal), shrink(vertical)
    joined = ImageChops.lighter(small_h, small_v).filter(ImageFilter.MaxFilter(3))
    tables = []
    for left, top, right, bottom in _components(joined):
        box_width, box_height = right - left, bottom - top
        if box_width < small_size[0] // 6 or box_height < 3:
            continue
        if box_width > small_size[0] * 0.8 and box_height > small_size[1] * 0.6:
            continue
        box = (left, top, right, bottom)
        rows = sum(1 for c in _components(small_h.crop(box)) if c[2] - c[0] >= box_width * 0.4)
        columns = sum(1 for c in _components(small_v.crop(box)) if c[3] - c[1] >= box_height * 0.4)
        if rows >= 2 and columns >= 2:
            tables.append(
                (
                    max(0, (left - 1) * factor),
                    max(0, (top - 1) * factor),
                    min(width, (right + 1) * factor),
                    min(height, (bottom + 1) * factor),
                )
            )
    return tuple(sorted(tables, key=lambda box: (box[1], box[0])))


def prepare_page(image: Image.Image) -> PreparedPage:
    """Steps 1 and 2 of the module documentation, and the table boxes."""
    gray = ImageOps.exif_transpose(image).convert("L")
    scale = _scale_for(gray)
    if abs(scale - 1) > 0.05:
        size = (max(1, round(gray.width * scale)), max(1, round(gray.height * scale)))
        gray = gray.resize(size, Image.Resampling.LANCZOS)
    evened = even_out(gray)
    skew = estimate_skew(ink_of(evened))
    if abs(skew) >= 0.1:
        evened = evened.rotate(skew, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=255)
    # Table rules are thin and grey: a lighter threshold than the text's, thickened
    # across the line by a pixel each way so a slightly tilted rule stays one run.
    ruling = ink_of(evened, RULE_THRESHOLD)
    unit = max(8, round(evened.width / 40))  # ~6 mm on an A4 page
    # Short rules find the tables (cells are small, a sheet in a photo is not flat);
    # they are erased only inside the tables. Elsewhere only long lines are erased, so
    # noisy text that happens to form a short run is never touched.
    horizontal = thin_lines(ruling, unit, horizontal=True)
    vertical = thin_lines(ruling, unit, horizontal=False)
    tables = find_tables(horizontal, vertical)
    rules = ImageChops.lighter(
        thin_lines(ruling, unit * 4, horizontal=True),
        thin_lines(ruling, unit * 4, horizontal=False),
    )
    short_rules = ImageChops.lighter(horizontal, vertical)
    for box in tables:
        rules.paste(ImageChops.lighter(rules.crop(box), short_rules.crop(box)), box[:2])
    cleaned = ImageChops.lighter(evened, rules.filter(ImageFilter.MaxFilter(5)))
    return PreparedPage(cleaned, tables, skew)


# --------------------------------------------------------------------------- reading


def _deadline_for(budget: float | None) -> float | None:
    """The `time.monotonic()` moment a job with `budget` seconds must end (None: none)."""
    return None if budget is None else time.monotonic() + budget


def _call_timeout(deadline: float | None) -> float:
    """Seconds the next `tesseract` call may take: `TESSERACT_TIMEOUT_SECONDS`, or what is
    left before `deadline`. Raises `_Timeout` when nothing is left."""
    if deadline is None:
        return TESSERACT_TIMEOUT_SECONDS
    left = deadline - time.monotonic()
    if left <= 0:
        raise _Timeout("the OCR time budget ran out")
    return min(TESSERACT_TIMEOUT_SECONDS, left)


def ocr_page(
    image: Image.Image,
    *,
    page: int = 1,
    language: str = DEFAULT_LANGUAGE,
    deadline: float | None = None,
) -> OcrResult:
    """Read one page: the prepared reading (see the module documentation), then the
    second, plain reading of the page as it came (`PSM_TABLE` on the grey original),
    appended after a blank line. Every `tesseract` call ends by `deadline`
    (`time.monotonic()`), or `_Timeout` is raised."""
    prepared = prepare_page(image)
    lines: list[_Line] = []
    rest = prepared.image.copy()
    for number, box in enumerate(prepared.tables, start=1):
        rest.paste(255, box)
        crop = prepared.image.crop(box)
        lines += run_tesseract(
            crop,
            psm=PSM_TABLE,
            timeout=_call_timeout(deadline),
            offset=box[:2],
            pass_number=number,
            page=page,
            language=language,
        )
    lines += run_tesseract(
        rest,
        psm=PSM_PAGE,
        timeout=_call_timeout(deadline),
        pass_number=0,
        page=page,
        language=language,
    )
    original = ImageOps.exif_transpose(image).convert("L")
    plain = run_tesseract(
        original,
        psm=PSM_TABLE,
        timeout=_call_timeout(deadline),
        page=page,
        reading=2,
        language=language,
    )
    words = tuple(word for line in (*lines, *plain) for word in line.words)
    text = "\n\n".join(part for part in (lines_to_text(lines), lines_to_text(plain)) if part)
    return OcrResult(text=text, words=words, pages=1)


def _open_image(data: bytes) -> Image.Image | OcrOutcome:
    """The decoded image, or the outcome that says why it cannot be read."""
    try:
        with Image.open(io.BytesIO(data)) as probe:
            width, height = probe.size
            if width * height > MAX_IMAGE_PIXELS:
                return "unreadable", f"image too large to read ({width} x {height} pixels)"
            if min(width, height) < MIN_IMAGE_SIDE:
                return "unreadable", f"image too small to read ({width} x {height} pixels)"
            probe.load()
            return probe.copy()
    except (OSError, ValueError, Image.DecompressionBombError, SyntaxError) as error:
        return "corrupt", f"image cannot be decoded: {error}"


def _join_pages(results: list[tuple[int, OcrResult]], total: int) -> OcrResult:
    return OcrResult(
        text="\n\n".join(result.text for _, result in results if result.text),
        words=tuple(word for _, result in results for word in result.words),
        pages=len(results),
        pages_total=total,
        page_texts=tuple((number, result.text) for number, result in results),
    )


def ocr_image(
    data: bytes, language: str = DEFAULT_LANGUAGE, budget: float | None = None
) -> OcrOutcome:
    """OCR of a JPEG or PNG (see `OcrOutcome`) with the `language` models, within
    `budget` seconds (`timeout` when it runs out). For `run_isolated`."""
    deadline = _deadline_for(budget)
    image = _open_image(data)
    if not isinstance(image, Image.Image):
        return image
    try:
        return "ok", ocr_page(image, language=language, deadline=deadline)
    except _Timeout as error:
        return "timeout", str(error)


def ocr_pdf_pages(
    data: bytes,
    pages: int | Sequence[int] = DEFAULT_MAX_PDF_PAGES,
    language: str = DEFAULT_LANGUAGE,
    budget: float | None = None,
) -> OcrOutcome:
    """OCR of PDF pages: the first `pages` pages, or the pages with these indexes (from
    0: the pages `extraction.pdf_layer` flagged), each rendered at `TARGET_DPI` by
    pdfium and read with the `language` models. For `run_isolated`.

    `budget` (seconds) is shared by all pages: when it runs out after at least one page
    was read, the result has the pages read so far (`OcrResult.pages` below
    `pages_total`: the caller decides whether that is enough); on the first page it is
    `timeout`."""
    deadline = _deadline_for(budget)
    try:
        document = pypdfium2.PdfDocument(data)
    except pypdfium2.PdfiumError as error:
        return "corrupt", f"PDF cannot be opened: {error}"
    results: list[tuple[int, OcrResult]] = []
    wanted: list[int] = []
    try:
        count = len(document)
        if isinstance(pages, int):
            wanted = list(range(min(count, pages)))
        else:
            wanted = sorted({index for index in pages if 0 <= index < count})
        for index in wanted:
            if results and deadline is not None and time.monotonic() >= deadline:
                break
            page = document[index]
            try:
                width, height = page.get_size()
                scale = TARGET_DPI / 72
                if width * height * scale * scale > MAX_IMAGE_PIXELS:
                    scale = (MAX_IMAGE_PIXELS / (width * height)) ** 0.5
                bitmap = page.render(scale=scale, grayscale=True)
                try:
                    image = bitmap.to_pil()
                finally:
                    bitmap.close()
            finally:
                page.close()
            read = ocr_page(image, page=index + 1, language=language, deadline=deadline)
            results.append((index + 1, read))
    except pypdfium2.PdfiumError as error:
        return "corrupt", f"PDF page {len(results) + 1} cannot be rendered: {error}"
    except _Timeout as error:
        if not results:
            return "timeout", str(error)
    finally:
        document.close()
    return "ok", _join_pages(results, len(wanted))
