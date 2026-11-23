"""`degrade.pdf_to_image`: JPEG structure, determinism, RNG isolation, errors, readability."""

import contextlib
import hashlib
import io
import os
import random
import struct
import subprocess
import sys
import time
from pathlib import Path

import pypdfium2
import pytest
from PIL import Image, ImageStat, JpegImagePlugin
from weasyprint import HTML

from digital_mailroom.tools.synth.degrade import IMAGE_PROFILES, pdf_to_image

# White page with one large black rectangle (x 20-80 %, y 20-50 % of the page).
BLOCK_HTML = """<!doctype html><html><head><meta charset="utf-8"><style>
  @page { size: %(size)s; margin: 0; }
  html, body { margin: 0; padding: 0; background: #fff; }
  .box { position: absolute; left: 20%%; top: 20%%; width: 60%%; height: 30%%; background: #000; }
</style></head><body><div class="box"></div></body></html>"""


def _pdf(size: str = "A4") -> bytes:
    pdf = HTML(string=BLOCK_HTML % {"size": size}).write_pdf()
    assert isinstance(pdf, bytes)
    return pdf


@pytest.fixture(scope="module")
def pdf() -> bytes:
    return _pdf()


@pytest.fixture(scope="module")
def landscape_pdf() -> bytes:
    return _pdf("A4 landscape")


def _open(jpeg: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(jpeg))
    image.load()
    return image


def _segments(jpeg: bytes) -> list[tuple[int, bytes]]:
    """(marker, payload) for every segment up to and including SOS."""
    assert jpeg[:2] == b"\xff\xd8"
    position = 2
    found: list[tuple[int, bytes]] = []
    while True:
        assert jpeg[position] == 0xFF
        marker = jpeg[position + 1]
        (length,) = struct.unpack(">H", jpeg[position + 2 : position + 4])
        found.append((marker, jpeg[position + 4 : position + 2 + length]))
        if marker == 0xDA:
            break
        position += 2 + length
    assert jpeg[-2:] == b"\xff\xd9"
    return found


def _mean_grey(image: Image.Image, box: tuple[float, float, float, float]) -> float:
    w, h = image.size
    region = image.convert("L").crop(
        (int(box[0] * w), int(box[1] * h), int(box[2] * w), int(box[3] * h))
    )
    return ImageStat.Stat(region).mean[0]


def _two_page_pdf() -> bytes:
    document = pypdfium2.PdfDocument.new()
    document.new_page(595, 842)
    document.new_page(595, 842)
    buffer = io.BytesIO()
    try:
        document.save(buffer)
    finally:
        document.close()
    return buffer.getvalue()


# ------------------------------------------------------------------- module imports


def test_module_does_not_import_synth_only_dependencies() -> None:
    script = (
        "import sys\n"
        "import digital_mailroom.tools.synth.degrade\n"
        "bad = [m for m in ('faker', 'weasyprint', 'jinja2') if m in sys.modules]\n"
        "print(','.join(bad))\n"
    )
    result = subprocess.run(  # noqa: S603 - fixed interpreter and script
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
    )
    assert result.stdout.strip() == ""


# -------------------------------------------------------------------- JPEG structure


@pytest.mark.parametrize("profile", IMAGE_PROFILES)
def test_jpeg_is_baseline_with_only_jfif_metadata(pdf: bytes, profile: str) -> None:
    jpeg = pdf_to_image(pdf, seed=3, profile=profile)
    segments = _segments(jpeg)
    markers = [marker for marker, _ in segments]
    assert 0xC0 in markers  # SOF0: baseline DCT
    assert not {0xC1, 0xC2, 0xC3, 0xC9, 0xCA}.intersection(markers)
    assert segments[0][0] == 0xE0
    assert segments[0][1].startswith(b"JFIF\x00")
    # No APPn besides JFIF (EXIF=APP1, ICC=APP2, Adobe=APP14 ...), no COM.
    assert markers.count(0xE0) == 1
    assert not [m for m in markers if 0xE1 <= m <= 0xEF]
    assert 0xFE not in markers
    for needle in (b"Exif", b"ICC_PROFILE", b"http://ns.adobe.com", b"Photoshop"):
        assert needle not in jpeg


@pytest.mark.parametrize(("profile", "dpi"), [("scan", 200), ("phone", 72)])
def test_jfif_density_matches_the_profile(pdf: bytes, profile: str, dpi: int) -> None:
    payload = _segments(pdf_to_image(pdf, seed=3, profile=profile))[0][1]
    units, x_density, y_density = struct.unpack(">BHH", payload[7:12])
    assert (units, x_density, y_density) == (1, dpi, dpi)


@pytest.mark.parametrize("profile", IMAGE_PROFILES)
def test_chroma_is_subsampled_420(pdf: bytes, profile: str) -> None:
    image = _open(pdf_to_image(pdf, seed=3, profile=profile))
    assert JpegImagePlugin.get_sampling(image) == 2


# ---------------------------------------------------------------------- dimensions


def test_scan_size_is_the_page_at_200_dpi_for_both_orientations(
    pdf: bytes, landscape_pdf: bytes
) -> None:
    assert _open(pdf_to_image(pdf, seed=1, profile="scan")).size == (1654, 2339)
    assert _open(pdf_to_image(landscape_pdf, seed=1, profile="scan")).size == (2339, 1654)


def test_phone_canvas_is_swapped_for_landscape(pdf: bytes, landscape_pdf: bytes) -> None:
    assert _open(pdf_to_image(pdf, seed=1, profile="phone")).size == (1500, 2000)
    assert _open(pdf_to_image(landscape_pdf, seed=1, profile="phone")).size == (2000, 1500)


@pytest.mark.parametrize("profile", IMAGE_PROFILES)
def test_small_page_size_still_renders(profile: str) -> None:
    jpeg = pdf_to_image(_pdf("100mm 50mm"), seed=2, profile=profile)
    assert _open(jpeg).format == "JPEG"


# ------------------------------------------------------------------- determinism


@pytest.mark.parametrize("profile", IMAGE_PROFILES)
def test_seeds_0_to_20_are_repeatable_and_distinct(pdf: bytes, profile: str) -> None:
    first = {seed: pdf_to_image(pdf, seed=seed, profile=profile) for seed in range(21)}
    second = {seed: pdf_to_image(pdf, seed=seed, profile=profile) for seed in range(21)}
    assert first == second
    assert len(set(first.values())) == 21


def test_profiles_give_different_output_for_one_seed(pdf: bytes) -> None:
    assert pdf_to_image(pdf, seed=4, profile="scan") != pdf_to_image(pdf, seed=4, profile="phone")


@pytest.mark.parametrize("hashseed", ["0", "1", "987654"])
def test_output_does_not_depend_on_pythonhashseed(
    pdf: bytes, tmp_path: Path, hashseed: str
) -> None:
    source = tmp_path / "page.pdf"
    source.write_bytes(pdf)
    script = (
        "import hashlib, sys\n"
        "from pathlib import Path\n"
        "from digital_mailroom.tools.synth.degrade import pdf_to_image\n"
        "data = Path(sys.argv[1]).read_bytes()\n"
        "for seed in (0, 9):\n"
        "    for profile in ('scan', 'phone'):\n"
        "        out = pdf_to_image(data, seed=seed, profile=profile)\n"
        "        print(hashlib.sha256(out).hexdigest())\n"
    )
    result = subprocess.run(  # noqa: S603 - fixed interpreter and script
        [sys.executable, "-c", script, str(source)],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "PYTHONHASHSEED": hashseed, "PYTHONPATH": os.pathsep.join(sys.path)},
    )
    expected = [
        hashlib.sha256(pdf_to_image(pdf, seed=seed, profile=profile)).hexdigest()
        for seed in (0, 9)
        for profile in ("scan", "phone")
    ]
    assert result.stdout.split() == expected


@pytest.mark.parametrize("profile", IMAGE_PROFILES)
def test_input_bytes_are_not_modified(pdf: bytes, profile: str) -> None:
    data = bytearray(pdf)
    snapshot = bytes(data)
    pdf_to_image(bytes(data), seed=1, profile=profile)
    assert bytes(data) == snapshot
    # A bytearray may be accepted or rejected, but must never be changed.
    with contextlib.suppress(TypeError, ValueError):
        pdf_to_image(data, seed=1, profile=profile)  # type: ignore[arg-type]
    assert bytes(data) == snapshot


# -------------------------------------------------------------- global RNG isolation


@pytest.mark.parametrize("profile", IMAGE_PROFILES)
def test_global_random_state_is_untouched(pdf: bytes, profile: str) -> None:
    random.seed(1234)
    before = random.getstate()
    pdf_to_image(pdf, seed=5, profile=profile)
    assert random.getstate() == before


@pytest.mark.parametrize("profile", IMAGE_PROFILES)
def test_output_ignores_global_random_seed(pdf: bytes, profile: str) -> None:
    random.seed(1)
    first = pdf_to_image(pdf, seed=5, profile=profile)
    random.seed(99999)
    random.random()
    assert pdf_to_image(pdf, seed=5, profile=profile) == first


# ---------------------------------------------------------------------- error cases


def test_seed_is_keyword_only(pdf: bytes) -> None:
    with pytest.raises(TypeError):
        pdf_to_image(pdf, 1)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        pdf_to_image(pdf, 1, "scan")  # type: ignore[call-arg]


def test_seed_is_required(pdf: bytes) -> None:
    with pytest.raises(TypeError):
        pdf_to_image(pdf)  # type: ignore[call-arg]


@pytest.mark.parametrize("profile", ["Scan", "PHONE", "scan ", " scan", "", "Phone"])
def test_profile_names_are_case_and_whitespace_sensitive(pdf: bytes, profile: str) -> None:
    with pytest.raises(ValueError, match="unknown image profile"):
        pdf_to_image(pdf, seed=1, profile=profile)


def test_unknown_profile_is_reported_before_the_pdf_is_read() -> None:
    with pytest.raises(ValueError, match="unknown image profile"):
        pdf_to_image(b"garbage", seed=1, profile="fax")


@pytest.mark.parametrize("data", [None, 42, ["a"]])
def test_non_bytes_pdf_raises_type_or_value_error(data: object) -> None:
    with pytest.raises((TypeError, ValueError)):
        pdf_to_image(data, seed=1)  # type: ignore[arg-type]


@pytest.mark.xfail(
    strict=True,
    reason="BUG: degrade.py:245 passes a str straight to PdfDocument, which opens it as a "
    "file path (FileNotFoundError, or reads any local file) instead of rejecting it",
)
def test_str_input_is_not_treated_as_a_file_path(pdf: bytes, tmp_path: Path) -> None:
    source = tmp_path / "page.pdf"
    source.write_bytes(pdf)
    with pytest.raises((TypeError, ValueError)):
        pdf_to_image(str(source), seed=1)  # type: ignore[arg-type]


@pytest.mark.xfail(
    strict=True,
    reason="BUG: degrade.py:245 passes a Path straight to PdfDocument, which reads the file; "
    "the contract takes bytes only",
)
def test_path_input_is_rejected(pdf: bytes, tmp_path: Path) -> None:
    source = tmp_path / "page.pdf"
    source.write_bytes(pdf)
    with pytest.raises((TypeError, ValueError)):
        pdf_to_image(source, seed=1)  # type: ignore[arg-type]


@pytest.mark.parametrize("fraction", [0.1, 0.5, 0.9])
def test_truncated_pdf_is_a_value_error(pdf: bytes, fraction: float) -> None:
    with pytest.raises(ValueError):
        pdf_to_image(pdf[: int(len(pdf) * fraction)], seed=1)


def test_pdf_with_zero_pages_is_a_value_error() -> None:
    document = pypdfium2.PdfDocument.new()
    document.new_page(595, 842)
    document.del_page(0)
    buffer = io.BytesIO()
    try:
        document.save(buffer)
    finally:
        document.close()
    with pytest.raises(ValueError):
        pdf_to_image(buffer.getvalue(), seed=1)


@pytest.mark.parametrize("profile", IMAGE_PROFILES)
def test_pdf_with_two_pages_is_a_value_error(profile: str) -> None:
    with pytest.raises(ValueError, match="2 pages"):
        pdf_to_image(_two_page_pdf(), seed=1, profile=profile)


def test_jpeg_bytes_are_not_a_pdf(pdf: bytes) -> None:
    jpeg = pdf_to_image(pdf, seed=1)
    with pytest.raises(ValueError, match="PDF"):
        pdf_to_image(jpeg, seed=1)


@pytest.mark.parametrize("seed", [-1, 0, 2**63, 2**100, -(2**70)])
def test_extreme_integer_seeds_work(pdf: bytes, seed: int) -> None:
    jpeg = pdf_to_image(pdf, seed=seed, profile="scan")
    assert pdf_to_image(pdf, seed=seed, profile="scan") == jpeg


# --------------------------------------------------------------------- readability


@pytest.mark.parametrize("seed", range(8))
def test_scan_keeps_strong_contrast(pdf: bytes, seed: int) -> None:
    image = _open(pdf_to_image(pdf, seed=seed, profile="scan"))
    dark = _mean_grey(image, (0.3, 0.25, 0.7, 0.45))
    light = _mean_grey(image, (0.3, 0.6, 0.7, 0.85))
    assert dark < 70
    assert light > 200
    assert light - dark > 150


@pytest.mark.parametrize("seed", range(8))
def test_phone_keeps_strong_contrast_and_shows_the_desk(pdf: bytes, seed: int) -> None:
    image = _open(pdf_to_image(pdf, seed=seed, profile="phone"))
    dark = _mean_grey(image, (0.3, 0.27, 0.7, 0.43))
    light = _mean_grey(image, (0.3, 0.6, 0.7, 0.8))
    assert dark < 90
    assert light > 170
    assert light - dark > 110
    # Corners are desk: darker than the paper area below the rectangle.
    for box in ((0, 0, 0.03, 0.03), (0.97, 0, 1, 0.03), (0, 0.97, 0.03, 1), (0.97, 0.97, 1, 1)):
        assert _mean_grey(image, box) < light - 20


@pytest.mark.parametrize("profile", IMAGE_PROFILES)
def test_dark_share_matches_the_rectangle(pdf: bytes, profile: str) -> None:
    image = _open(pdf_to_image(pdf, seed=2, profile=profile)).convert("L")
    dark_share = sum(image.histogram()[:60]) / (image.width * image.height)
    # The rectangle covers 18 % of the page; the page fills most of the frame.
    assert 0.08 < dark_share < 0.25


# ------------------------------------------------------------------------ performance


@pytest.mark.parametrize("profile", IMAGE_PROFILES)
def test_one_a4_page_is_fast_enough(pdf: bytes, profile: str) -> None:
    pdf_to_image(pdf, seed=0, profile=profile)  # warm-up
    start = time.perf_counter()
    pdf_to_image(pdf, seed=1, profile=profile)
    assert time.perf_counter() - start < 3.0
