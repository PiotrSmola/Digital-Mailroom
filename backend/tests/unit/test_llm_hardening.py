"""Review fixes of stage 3 in `llm`: the API key stays out of `repr`, a huge photo is
refused before its pixels are decoded, and the PDF text layer is offered only as a hint.
"""

import io
import struct
import zlib

import pytest
from PIL import Image, ImageFile, ImageOps

from digital_mailroom.llm import images, prompts
from digital_mailroom.llm.openai_compatible import ProviderConfig

API_KEY = "sk-not-a-real-key-123"


# -------------------------------------------------------------------------- api key


def test_the_api_key_is_not_in_the_repr_of_the_provider_config() -> None:
    config = ProviderConfig(
        kind="ollama",
        base_url="http://ollama:11434/v1",
        api_key=API_KEY,
        text_model="t",
        vision_model="v",
    )
    for text in (repr(config), str(config), f"{config!r}", repr([config])):
        assert API_KEY not in text
        assert "api_key" not in text
    assert "http://ollama:11434/v1" in repr(config)  # the rest is still shown
    assert config.api_key == API_KEY


# --------------------------------------------------------------------- pixel guard


def _png_header_only(width: int, height: int, color_type: int = 0) -> bytes:
    """A PNG that declares `width` x `height` but holds one row of pixel data: opening
    it reads the size, decoding it would allocate the whole image (and then fail)."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    # 8 bits per sample; colour type 0 = grey ("L"), 6 = RGBA.
    header = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    pixels = zlib.compress(b"\x00" + b"\xff" * width)
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")
    )


def test_an_image_over_the_pixel_limit_is_refused_before_decoding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    side = 8000  # 64 million pixels: over the limit, under Pillow's own warning
    assert side * side > images.MAX_IMAGE_PIXELS
    assert side * side < (Image.MAX_IMAGE_PIXELS or 0)
    data = _png_header_only(side, side)
    with Image.open(io.BytesIO(data)) as probe:
        assert probe.size == (side, side)

    def no_decoding(*_: object, **__: object) -> None:
        raise AssertionError("the pixels were decoded")

    monkeypatch.setattr(ImageOps, "exif_transpose", no_decoding)
    monkeypatch.setattr(ImageFile.ImageFile, "load", no_decoding)
    outcome = images.page_images(data, 3, 1600)

    assert outcome[0] == "unreadable"
    assert "too large" in str(outcome[1]) and "8000 x 8000" in str(outcome[1])


class _Decoded(Exception):
    """Raised by a patched decoder: the guard let the image through."""


def _decoding_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def decoded(*_: object, **__: object) -> None:
        raise _Decoded

    monkeypatch.setattr(ImageFile.ImageFile, "load", decoded)


def test_the_decoded_size_is_bounded_by_the_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    side = 7000  # 49 million pixels: under the pixel limit
    assert side * side <= images.MAX_IMAGE_PIXELS
    assert side * side * 4 > images.MAX_DECODED_BYTES >= side * side
    _decoding_raises(monkeypatch)

    rgba = images.page_images(_png_header_only(side, side, color_type=6), 3, 1600)
    assert rgba[0] == "unreadable"
    assert "mode RGBA" in str(rgba[1]) and "MiB" in str(rgba[1])
    with pytest.raises(_Decoded):  # grey: one byte per pixel, so it is decoded
        images.page_images(_png_header_only(side, side, color_type=0), 3, 1600)


def _page(outcome: images.PageImages) -> bytes:
    assert outcome[0] == "ok", outcome
    pages = outcome[1]
    assert isinstance(pages, list) and len(pages) == 1
    return pages[0]


def _encoded(size: tuple[int, int], image_format: str, **options: object) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (200, 200, 200)).save(buffer, format=image_format, **options)
    return buffer.getvalue()


def test_a_jpeg_is_decoded_scaled_down(monkeypatch: pytest.MonkeyPatch) -> None:
    # 2000 x 2000 RGB needs about 15 MiB at full size; at 1/4 scale (still covering 400
    # pixels) under 1 MiB. With a 4 MiB limit only the scaled decoding fits.
    monkeypatch.setattr(images, "MAX_DECODED_BYTES", 4 * 2**20)
    jpeg = images.page_images(_encoded((2000, 2000), "JPEG"), 3, 400)
    png = images.page_images(_encoded((2000, 2000), "PNG"), 3, 400)

    with Image.open(io.BytesIO(_page(jpeg))) as page:
        assert page.size == (400, 400)
    assert png[0] == "unreadable" and "too large" in str(png[1])  # PNG has no draft mode


def test_the_exif_rotation_is_still_applied() -> None:
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation: rotate 90 degrees clockwise to display
    outcome = images.page_images(_encoded((300, 200), "JPEG", exif=exif.tobytes()), 3, 1600)
    with Image.open(io.BytesIO(_page(outcome))) as page:
        assert page.size == (200, 300)


@pytest.mark.parametrize("image_format", ["BMP", "GIF", "TIFF"])
def test_only_jpeg_and_png_are_decoded(image_format: str) -> None:
    outcome = images.page_images(_encoded((50, 50), image_format), 3, 1600)
    assert outcome[0] == "unreadable"
    assert "UnidentifiedImageError" in str(outcome[1])


def test_the_pixel_limit_matches_the_ocr_limit() -> None:
    from digital_mailroom.extraction import ocr

    assert images.MAX_IMAGE_PIXELS == ocr.MAX_IMAGE_PIXELS


def test_an_image_under_the_limit_is_still_rendered() -> None:
    buffer = io.BytesIO()
    Image.new("L", (4000, 3000), 255).save(buffer, format="PNG")  # 12 million pixels
    outcome = images.page_images(buffer.getvalue(), 3, 1600)
    assert outcome[0] == "ok"
    pages = outcome[1]
    assert isinstance(pages, list)
    with Image.open(io.BytesIO(pages[0])) as page:
        assert page.size == (1600, 1200)


# ------------------------------------------------------------------------- prompts


def test_the_text_layer_is_only_a_hint_and_the_images_are_the_source() -> None:
    intro = prompts.TEXT_LAYER_INTRO.lower()
    assert "exact characters" not in intro
    assert "take the spelling" not in intro
    assert "only as a hint" in intro
    assert "the images are right" in intro
    pages = prompts.PDF_IMAGES_INTRO.format(count=2)
    assert "(2)" in pages
    assert "read every value from these images" in pages.lower()
