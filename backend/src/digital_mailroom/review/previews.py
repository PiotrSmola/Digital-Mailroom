"""Page previews: page `n` of a PDF or an image as a PNG at most 1600 px wide, cached.

`GET /api/documents/{id}/pages/{n}.png` (`docs/api/openapi.yaml`, `getDocumentPage`):
PDF pages are rendered at 150 dpi, photos and scans scaled down and turned upright by
their EXIF orientation. KSeF XML and e-mails have no pages.

Rendering runs native code on uploaded bytes (pdfium, the image decoders), so it runs in
a child process that is killed on its time limit (`pipeline.isolation.run_isolated`),
at most `MAX_CONCURRENT_RENDERS` at a time per process. A rendered page is kept under
`DATA_DIR/pages/<sha[:2]>/<sha>-<n>.png` (content-addressed like the documents, written
atomically), so each page is rendered once.

This module is imported by the child process: it keeps its imports light.
"""

import asyncio
import contextlib
import dataclasses
import io
import math
import os
import tempfile
import warnings
from pathlib import Path
from typing import Final

import pypdfium2
from PIL import Image, ImageOps

from digital_mailroom.pipeline.isolation import run_isolated

PDF_CONTENT_TYPE: Final = "application/pdf"
IMAGE_CONTENT_TYPES: Final = frozenset({"image/jpeg", "image/png"})
PREVIEW_CONTENT_TYPES: Final = frozenset({PDF_CONTENT_TYPE, *IMAGE_CONTENT_TYPES})

PAGES_DIR: Final = "pages"
MAX_WIDTH: Final = 1600
PDF_DPI: Final = 150
POINTS_PER_INCH: Final = 72
# A preview never has more pixels than this (a very tall page is scaled down further).
MAX_PIXELS: Final = MAX_WIDTH * MAX_WIDTH * 3
# Images with more pixels than this are refused (decompression bombs).
MAX_SOURCE_PIXELS: Final = 80_000_000
RENDER_TIME_LIMIT_SECONDS: Final = 30.0
MAX_CONCURRENT_RENDERS: Final = 2

_render_slots: asyncio.Semaphore | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class Rendered:
    """What the child answers: the PNG of the page, or why there is none."""

    page_count: int
    png: bytes | None  # None: no such page (or an unreadable file, see `problem`)
    problem: str | None = None  # an unreadable file: English reason for the log


def _scale_for(width: float, height: float, scale: float) -> float:
    """`scale`, reduced so the result is at most `MAX_WIDTH` wide and `MAX_PIXELS` big."""
    if width <= 0 or height <= 0:
        return scale
    scale = min(scale, MAX_WIDTH / width)
    return min(scale, math.sqrt(MAX_PIXELS / (width * height)))


def _fit(image: Image.Image) -> Image.Image:
    """At most `MAX_WIDTH` wide (pdfium may round a pixel up)."""
    if image.width <= MAX_WIDTH:
        return image
    height = max(1, round(image.height * MAX_WIDTH / image.width))
    return image.resize((MAX_WIDTH, height), Image.Resampling.LANCZOS)


def _png(image: Image.Image) -> bytes:
    if image.mode not in ("RGB", "RGBA", "L", "LA"):
        image = image.convert("RGBA" if "A" in image.getbands() else "RGB")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=False, compress_level=6)
    return buffer.getvalue()


def _render_pdf(path: str, number: int) -> Rendered:
    try:
        document = pypdfium2.PdfDocument(path)
    except pypdfium2.PdfiumError as error:
        return Rendered(page_count=0, png=None, problem=f"PDF cannot be opened: {error}")
    try:
        count = len(document)
        if number > count:
            return Rendered(page_count=count, png=None)
        page = document[number - 1]
        try:
            width, height = page.get_size()
            scale = _scale_for(width, height, PDF_DPI / POINTS_PER_INCH)
            bitmap = page.render(scale=scale)
            try:
                return Rendered(page_count=count, png=_png(_fit(bitmap.to_pil())))
            finally:
                bitmap.close()
        finally:
            page.close()
    except pypdfium2.PdfiumError as error:
        return Rendered(page_count=0, png=None, problem=f"PDF page cannot be read: {error}")
    finally:
        document.close()


def _render_image(path: str, number: int) -> Rendered:
    if number > 1:
        return Rendered(page_count=1, png=None)
    Image.MAX_IMAGE_PIXELS = MAX_SOURCE_PIXELS
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as source:
                source.draft("RGB", (MAX_WIDTH, MAX_WIDTH * 4))  # JPEG: decode smaller
                image = ImageOps.exif_transpose(source)
                scale = _scale_for(image.width, image.height, 1.0)
                if scale < 1.0:
                    size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
                    image = image.resize(size, Image.Resampling.LANCZOS)
                return Rendered(page_count=1, png=_png(_fit(image)))
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
        return Rendered(page_count=0, png=None, problem=f"image cannot be read: {error!r}")
    except Image.DecompressionBombWarning as error:
        return Rendered(page_count=0, png=None, problem=f"image too large: {error}")


def render_page(path: str, content_type: str, number: int) -> Rendered:
    """Page `number` (1-based) of the file at `path`. Runs in the child process."""
    if content_type == PDF_CONTENT_TYPE:
        return _render_pdf(path, number)
    return _render_image(path, number)


# --------------------------------------------------------------------- the cache


def cached_page_path(data_dir: Path, sha256: str, number: int) -> Path:
    return data_dir / PAGES_DIR / sha256[:2] / f"{sha256}-{number}.png"


def _write_atomically(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=target.parent, prefix=".page-", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(name, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(name)
        raise


def _slots() -> asyncio.Semaphore:
    global _render_slots
    if _render_slots is None:
        _render_slots = asyncio.Semaphore(MAX_CONCURRENT_RENDERS)
    return _render_slots


async def page_preview(
    source: Path, *, content_type: str, sha256: str, number: int, data_dir: Path
) -> tuple[Path | None, Rendered | None]:
    """The cached PNG of page `number`, rendering it first if needed.

    Returns `(path, None)` for a cached page and `(path, rendered)` for one rendered now;
    `(None, rendered)` when there is no such page or the file cannot be read
    (`rendered.problem`). Raises `pipeline.isolation.IsolatedTimeout` or
    `IsolatedCrash` when the renderer did not answer.
    """
    target = cached_page_path(data_dir, sha256, number)
    if await asyncio.to_thread(target.is_file):
        return target, None
    async with _slots():
        rendered = await run_isolated(
            render_page, str(source), content_type, number, time_limit=RENDER_TIME_LIMIT_SECONDS
        )
    if rendered.png is None:
        return None, rendered
    await asyncio.to_thread(_write_atomically, target, rendered.png)
    return target, rendered
