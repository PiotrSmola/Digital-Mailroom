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
# Largest decoded image in memory. Pillow keeps 1 byte per pixel for "1", "L" and "P",
# 2 for 16-bit grey, and 4 for everything else (RGB is stored padded to 32 bits), so this
# admits a 60-million-pixel grey scan but only 40 million pixels of colour. A JPEG is
# decoded scaled down (`draft`) first, so a big photo rarely gets near it.
MAX_DECODED_BYTES: Final = 160 * 1024 * 1024
# Only what the intake accepts (`intake.filetypes`): no other Pillow decoder runs.
IMAGE_FORMATS: Final = ("JPEG", "PNG")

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


def _bytes_per_pixel(mode: str) -> int:
    if mode in ("1", "L", "P"):
        return 1
    if mode.startswith("I;16"):
        return 2
    return 4


def _picture(data: bytes, max_side: int) -> PageImages:
    try:
        with Image.open(io.BytesIO(data), formats=IMAGE_FORMATS) as image:
            # `open` reads only the header: the size is checked before anything decodes
            # the pixels, so a huge image costs no memory.
            width, height = image.size
            if width * height > MAX_IMAGE_PIXELS:
                return "unreadable", (
                    f"image too large: {width} x {height} pixels "
                    f"(at most {MAX_IMAGE_PIXELS:,} pixels)"
                )
            # A JPEG decodes at 1/2, 1/4 or 1/8 scale when that still covers `max_side`
            # (the box is square, so a later EXIF rotation does not matter).
            image.draft(None, (max_side, max_side))
            width, height = image.size
            decoded = width * height * _bytes_per_pixel(image.mode)
            if decoded > MAX_DECODED_BYTES:
                return "unreadable", (
                    f"image too large: {width} x {height} pixels in mode {image.mode} "
                    f"need {decoded // 2**20} MiB (at most {MAX_DECODED_BYTES // 2**20} MiB)"
                )
            # Shrink first, then apply a phone photo's rotation: Pillow transposes into
            # a new image even "in place", so that copy is only thumbnail-sized (the box
            # is square: the rotation does not change what fits).
            image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            ImageOps.exif_transpose(image, in_place=True)
            return "ok", [_jpeg(image)]
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as error:
        return "unreadable", f"image cannot be read: {type(error).__name__}: {error}"


def page_images(data: bytes, max_pages: int, max_side: int) -> PageImages:
    """JPEG page images of a PDF (at most `max_pages`) or of a JPEG/PNG file (one)."""
    if data.startswith(PDF_MAGIC):
        return _pdf_pages(data, max_pages, max_side)
    return _picture(data, max_side)
