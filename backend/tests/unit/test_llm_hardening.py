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


def _png_header_only(width: int, height: int) -> bytes:
    """A PNG that declares `width` x `height` but holds one row of pixel data: opening
    it reads the size, decoding it would allocate the whole image (and then fail)."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)  # 8-bit grayscale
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
