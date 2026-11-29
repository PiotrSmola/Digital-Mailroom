"""QA of the OCR layer (`extraction.ocr`) and its process isolation (`run_isolated`).

Gaps covered: a timeout or a cancellation kills the Tesseract child (no orphan process in
the container), corrupt / oversized / tiny images, EXIF rotation, blank pages and
deterministic output.
"""

import asyncio
import io
import json
import time
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from digital_mailroom.extraction import ocr
from digital_mailroom.pipeline.isolation import IsolatedTimeout, run_isolated

EXAMPLES = Path("/datasets/examples")
needs_examples = pytest.mark.skipif(
    not (EXAMPLES / "manifest.jsonl").exists(), reason="the committed examples are not mounted"
)


def tesseract_pids() -> set[int]:
    """Ids of live processes named `tesseract` in this container (read from /proc).

    A killed child whose parent is gone becomes a zombie (state `Z`) until the container's
    PID 1 reaps it; a zombie runs nothing, so it is not counted.
    """
    pids: set[int] = set()
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
        except OSError:
            continue
        name = stat[stat.index("(") + 1 : stat.rindex(")")]
        state = stat[stat.rindex(")") + 2 :].split()[0]
        if name == "tesseract" and state != "Z":
            pids.add(int(entry.name))
    return pids


async def wait_for_new_tesseract(before: set[int], seconds: float = 20) -> set[int]:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        new = tesseract_pids() - before
        if new:
            return new
        await asyncio.sleep(0.05)
    raise AssertionError("no tesseract process started")


async def assert_gone(pids: set[int], seconds: float = 5) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not pids & tesseract_pids():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"orphan tesseract processes: {sorted(pids & tesseract_pids())}")


def read_noise(side: int, timeout: float) -> int:
    """A Tesseract reading that takes long (noise at `--psm 6`); runs in the child."""
    ocr.run_tesseract(Image.effect_noise((side, side), 90), psm=ocr.PSM_TABLE, timeout=timeout)
    return 0


def png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def jpeg(image: Image.Image, **options: Any) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", **options)
    return buffer.getvalue()


# ----------------------------------------------------------------- no orphan processes


async def test_the_run_isolated_timeout_kills_the_tesseract_child() -> None:
    before = tesseract_pids()
    call = asyncio.create_task(run_isolated(read_noise, 3000, 120.0, time_limit=2.0))
    started = await wait_for_new_tesseract(before)
    with pytest.raises(IsolatedTimeout):
        await call
    await assert_gone(started)


async def test_cancelling_the_call_kills_the_tesseract_child() -> None:
    before = tesseract_pids()
    call = asyncio.create_task(run_isolated(read_noise, 3000, 120.0, time_limit=120.0))
    started = await wait_for_new_tesseract(before)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    await assert_gone(started)


async def test_a_tesseract_call_that_runs_out_of_time_leaves_no_process() -> None:
    before = tesseract_pids()
    noise = Image.effect_noise((3000, 3000), 90)
    with pytest.raises(ocr._Timeout, match=r"took longer than 0\.5 s"):
        await asyncio.to_thread(ocr.run_tesseract, noise, psm=ocr.PSM_TABLE, timeout=0.5)
    await assert_gone(tesseract_pids() - before)
    assert tesseract_pids() - before == set()


async def test_ocr_image_reports_a_tesseract_timeout_as_a_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = ocr.run_tesseract

    def hurried(image: Image.Image, **kwargs: Any) -> Any:
        return original(image, **{**kwargs, "timeout": 0.3})

    monkeypatch.setattr(ocr, "run_tesseract", hurried)
    before = tesseract_pids()
    outcome = await asyncio.to_thread(ocr.ocr_image, png(Image.effect_noise((2000, 2000), 90)))
    assert outcome[0] == "timeout"
    assert "longer than 0.3 s" in outcome[1]
    await assert_gone(tesseract_pids() - before)


# --------------------------------------------------------------------- bad images


@pytest.mark.parametrize(
    "data",
    [b"", b"not an image at all", b"\xff\xd8\xff\xe0" + b"\x00" * 50, b"\x89PNG\r\n\x1a\n" + b"x"],
    ids=["empty", "text", "jpeg-header-only", "png-header-only"],
)
def test_garbage_is_corrupt_not_an_exception(data: bytes) -> None:
    outcome = ocr.ocr_image(data)
    assert outcome[0] == "corrupt"
    assert "cannot be decoded" in outcome[1]


def test_a_truncated_jpeg_never_raises() -> None:
    page = Image.effect_noise((600, 600), 60).convert("RGB")
    whole = jpeg(page, quality=90)
    # Cut inside the header: not an image. Cut in the middle: Pillow may still decode what
    # is there (the grey rest), so either outcome is acceptable, an exception is not.
    assert ocr.ocr_image(whole[:100])[0] == "corrupt"
    assert ocr.ocr_image(whole[: len(whole) // 2])[0] in ("ok", "corrupt")


def test_an_oversized_image_is_refused_before_it_is_decoded() -> None:
    side = 8000  # 64 million pixels, more than MAX_IMAGE_PIXELS
    assert side * side > ocr.MAX_IMAGE_PIXELS
    started = time.monotonic()
    outcome = ocr.ocr_image(png(Image.new("L", (side, side), 255)))
    assert outcome[0] == "unreadable"
    assert "too large" in outcome[1]
    assert time.monotonic() - started < 20


def test_a_decompression_bomb_is_refused() -> None:
    outcome = ocr.ocr_image(png(Image.new("1", (14_000, 14_000), 1)))
    assert outcome[0] in ("unreadable", "corrupt")


@pytest.mark.parametrize("size", [(20, 20), (31, 900), (900, 31)])
def test_a_tiny_image_is_unreadable(size: tuple[int, int]) -> None:
    outcome = ocr.ocr_image(png(Image.new("L", size, 255)))
    assert outcome[0] == "unreadable"
    assert "too small" in outcome[1]


def test_a_corrupt_scanned_pdf_is_corrupt() -> None:
    assert ocr.ocr_pdf_pages(b"%PDF-1.4 broken")[0] == "corrupt"


# ------------------------------------------------------------- blank pages, rotation


@pytest.mark.slow
def test_a_blank_page_has_no_text() -> None:
    page = Image.new("RGB", (1240, 1754), (255, 255, 255))
    outcome = ocr.ocr_image(jpeg(page))
    assert outcome[0] == "ok"
    assert outcome[1].text.strip() == ""
    assert outcome[1].words == ()
    pdf = io.BytesIO()
    page.save(pdf, format="PDF")
    scanned = ocr.ocr_pdf_pages(pdf.getvalue())
    assert scanned[0] == "ok"
    assert scanned[1].text.strip() == ""
    assert scanned[1].pages == 1


def _entry(path: str) -> dict[str, Any]:
    for line in (EXAMPLES / "manifest.jsonl").read_text(encoding="utf-8").splitlines():
        entry = json.loads(line)
        if entry["path"] == path:
            assert isinstance(entry, dict)
            return entry
    raise AssertionError(path)


@needs_examples
@pytest.mark.slow
def test_exif_orientation_is_applied_before_reading() -> None:
    entry = _entry("invoice/image/0000-scan.jpg")
    number = entry["expected"]["number"]
    upright = Image.open(EXAMPLES / entry["path"]).convert("RGB")
    # Stored a quarter turn counter-clockwise, with the tag that says "turn it back".
    sideways = upright.rotate(90, expand=True)
    exif = Image.Exif()
    exif[0x0112] = 6
    tagged = jpeg(sideways, quality=95, exif=exif.tobytes())
    untagged = jpeg(sideways, quality=95)

    outcome = ocr.ocr_image(tagged)
    assert outcome[0] == "ok"
    assert number in outcome[1].text.replace(" ", "")
    # Without the tag the page really is sideways and is not read.
    blind = ocr.ocr_image(untagged)
    assert blind[0] == "ok"
    assert number not in blind[1].text.replace(" ", "")


@needs_examples
@pytest.mark.slow
async def test_the_same_image_gives_the_same_text() -> None:
    data = (EXAMPLES / "invoice/image/0002-scan.jpg").read_bytes()
    first = ocr.ocr_image(data)
    second = ocr.ocr_image(data)
    third = await run_isolated(ocr.ocr_image, data, time_limit=120)
    assert first[0] == second[0] == third[0] == "ok"
    assert first[1] == second[1] == third[1]
    assert first[1].text.strip()
