"""Page images for a vision model: PDF pages rendered by pdfium, photos and scans resized.

`page_images(data, max_pages, max_side)` returns JPEG bytes, one per page (a photo or a
scan is one page), each at most `max_side` pixels on its longer side. A vision model
downsizes far below that anyway; bigger images only cost encoding time and request size.

pdfium and image decoding are native code that may hang or crash on a hostile file, so
callers run this through `pipeline.isolation.run_isolated` (a child process, killed on
timeout). The module imports only what rendering needs (no HTTP client), so a fresh
child starts quickly. For the same reason it returns an expected failure as a value
(`("unreadable", reason)`) instead of raising: the child's exceptions travel back only
as text.
"""

import io
from typing import Final, Literal

import pypdfium2
from PIL import Image, ImageOps, UnidentifiedImageError

PDF_MAGIC: Final = b"%PDF-"
JPEG_QUALITY: Final = 90
# Rendering resolution cap for PDF pages: 200 dpi reads small print well.
MAX_RENDER_DPI: Final = 200
POINTS_PER_INCH: Final = 72
# Largest photo or scan decoded (as `extraction.ocr.MAX_IMAGE_PIXELS`; repeated here so
# the child process does not import the OCR module): an A4 page at 600 dpi is about 35
# million pixels. Pillow's own bomb check (about 89 million pixels) only warns up to
# twice that, and would still decode such an image.
MAX_IMAGE_PIXELS: Final = 60_000_000

type PageImages = tuple[Literal["ok"], list[bytes]] | tuple[Literal["unreadable"], str]


def _jpeg(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    return buffer.getvalue()


def _pdf_pages(data: bytes, max_pages: int, max_side: int) -> PageImages:
    try:
        document = pypdfium2.PdfDocument(data)
    except pypdfium2.PdfiumError as error:
        return "unreadable", f"PDF cannot be opened: {error}"
    images: list[bytes] = []
    try:
        for index in range(min(len(document), max_pages)):
            page = document[index]
            try:
                width, height = page.get_size()  # in points
                longer = max(width, height, 1.0)
                scale = min(max_side / longer, MAX_RENDER_DPI / POINTS_PER_INCH)
                bitmap = page.render(scale=scale)
                try:
                    images.append(_jpeg(bitmap.to_pil()))
                finally:
                    bitmap.close()
            finally:
                page.close()
    except pypdfium2.PdfiumError as error:
        return "unreadable", f"PDF page {len(images) + 1} cannot be rendered: {error}"
    finally:
        document.close()
    if not images:
        return "unreadable", "the PDF has no pages"
    return "ok", images


def _picture(data: bytes, max_side: int) -> PageImages:
    try:
        with Image.open(io.BytesIO(data)) as opened:
            # `open` reads only the header; the size is checked before anything decodes
            # the pixels (`exif_transpose` does), so a huge image costs no memory.
            width, height = opened.size
            if width * height > MAX_IMAGE_PIXELS:
                return "unreadable", (
                    f"image too large: {width} x {height} pixels "
                    f"(at most {MAX_IMAGE_PIXELS:,} pixels)"
                )
            image = ImageOps.exif_transpose(opened)  # phone photos: apply the rotation
            image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            return "ok", [_jpeg(image)]
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as error:
        return "unreadable", f"image cannot be read: {type(error).__name__}: {error}"


def page_images(data: bytes, max_pages: int, max_side: int) -> PageImages:
    """JPEG page images of a PDF (at most `max_pages`) or of a JPEG/PNG file (one)."""
    if data.startswith(PDF_MAGIC):
        return _pdf_pages(data, max_pages, max_side)
    return _picture(data, max_side)
