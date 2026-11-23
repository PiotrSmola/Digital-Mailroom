"""`degrade.pdf_to_image`: one-page PDF to a deterministic scan- or phone-like JPEG."""

import dataclasses
import hashlib
import io
import json
import random
import subprocess
import sys
from pathlib import Path

import pypdfium2
import pytest
from PIL import Image, ImageStat
from weasyprint import HTML

from digital_mailroom.tools.synth import degrade
from digital_mailroom.tools.synth.degrade import (
    IMAGE_PROFILES,
    MAX_RENDER_PIXELS,
    PROFILES,
    PhoneProfile,
    ScanProfile,
    pdf_to_image,
    pdf_to_image_with_params,
)

# Invoice-like page: large heading, a table and 8-9 pt text, Polish diacritics.
INVOICE_HTML = """<!doctype html>
<html lang="pl"><head><meta charset="utf-8"><style>
  @page { size: A4; margin: 16mm; }
  body { font-family: 'DejaVu Sans'; font-size: 9pt; color: #111; }
  h1 { font-size: 22pt; margin: 0 0 4mm; }
  .parties { display: flex; gap: 10mm; margin-bottom: 6mm; }
  .parties div { flex: 1; }
  table { width: 100%; border-collapse: collapse; font-size: 8pt; }
  th, td { border: 0.6pt solid #444; padding: 1.5mm; text-align: left; }
  th { background: #e4e4e4; }
  td.num { text-align: right; }
  .small { font-size: 8pt; color: #333; }
  .total { font-size: 12pt; font-weight: bold; margin-top: 5mm; }
</style></head><body>
  <h1>Faktura VAT nr FV/2026/11/0457</h1>
  <p>Data wystawienia: 15.11.2026 &middot; Data sprzedaży: 14.11.2026 &middot; Gdańsk</p>
  <div class="parties">
    <div><b>Sprzedawca</b><br>Przedsiębiorstwo Usługowe „Żuraw” Sp. z o.o.<br>
      ul. Świętojańska 12/4<br>81-372 Gdynia<br>NIP 583-274-10-92</div>
    <div><b>Nabywca</b><br>Cyfrowa Kancelaria Łódź S.A.<br>ul. Piotrkowska 101<br>
      90-425 Łódź<br>NIP 725-001-23-45</div>
  </div>
  <table>
    <tr><th>Lp.</th><th>Nazwa towaru lub usługi</th><th>J.m.</th><th>Ilość</th>
      <th>Cena netto</th><th>Wartość netto</th><th>VAT</th></tr>
    <tr><td>1</td><td>Serwis klimatyzacji &ndash; przegląd okresowy</td><td>usł.</td>
      <td class="num">1</td><td class="num">650,00</td><td class="num">650,00</td>
      <td>23%</td></tr>
    <tr><td>2</td><td>Wymiana filtra kabinowego węglowego</td><td>szt.</td>
      <td class="num">2,5</td><td class="num">48,20</td><td class="num">120,50</td>
      <td>23%</td></tr>
    <tr><td>3</td><td>Książka „Prawo podatkowe &ndash; zagadnienia”</td><td>szt.</td>
      <td class="num">3</td><td class="num">89,00</td><td class="num">267,00</td>
      <td>5%</td></tr>
  </table>
  <p class="total">Do zapłaty: 1 228,07 zł</p>
  <p class="small">Forma płatności: przelew &middot; Termin płatności: 29.11.2026<br>
    Rachunek: 61 1090 1014 0000 0712 1981 2874<br>
    Zażółć gęślą jaźń. ZAŻÓŁĆ GĘŚLĄ JAŹŃ. Uwagi: dziękujemy za terminową płatność.</p>
</body></html>"""


def _pdf(html: str) -> bytes:
    pdf = HTML(string=html).write_pdf()
    assert isinstance(pdf, bytes)
    return pdf


@pytest.fixture(scope="module")
def invoice_pdf() -> bytes:
    return _pdf(INVOICE_HTML)


def _open(jpeg: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(jpeg))
    image.load()
    return image


def test_profiles_are_the_documented_ones() -> None:
    assert IMAGE_PROFILES == ("scan", "phone", "phone_hard")


@pytest.mark.parametrize("profile", IMAGE_PROFILES)
def test_returns_a_clean_rgb_jpeg(invoice_pdf: bytes, profile: str) -> None:
    jpeg = pdf_to_image(invoice_pdf, seed=7, profile=profile)
    image = _open(jpeg)
    assert image.format == "JPEG"
    assert image.mode == "RGB"
    assert not image.getexif()
    assert {"exif", "icc_profile", "comment", "xmp"}.isdisjoint(image.info)
    # Mostly light paper with clearly dark text: the page content survived.
    grey = image.convert("L")
    histogram = grey.histogram()
    dark_share = sum(histogram[:100]) / (image.width * image.height)
    assert 0.005 < dark_share < 0.3


def test_scan_keeps_the_page_size_at_200_dpi(invoice_pdf: bytes) -> None:
    image = _open(pdf_to_image(invoice_pdf, seed=1, profile="scan"))
    assert image.size == (1654, 2339)  # A4 at 200 dpi
    assert image.info["dpi"] == pytest.approx((200, 200))
    assert ImageStat.Stat(image.convert("L")).mean[0] > 180


def test_phone_puts_the_page_on_a_fixed_size_photo(invoice_pdf: bytes) -> None:
    image = _open(pdf_to_image(invoice_pdf, seed=1, profile="phone"))
    assert image.size == (1500, 2000)
    # The corners show the desk, not the page.
    corners = [(5, 5), (image.width - 6, 5), (5, image.height - 6)]
    assert all(min(image.getpixel(corner)) < 225 for corner in corners)  # type: ignore[arg-type]


@pytest.mark.parametrize("profile", IMAGE_PROFILES)
def test_same_arguments_give_the_same_bytes(invoice_pdf: bytes, profile: str) -> None:
    first = pdf_to_image(invoice_pdf, seed=42, profile=profile)
    assert pdf_to_image(invoice_pdf, seed=42, profile=profile) == first
    assert pdf_to_image(invoice_pdf, seed=43, profile=profile) != first


@pytest.mark.slow
def test_output_is_identical_in_a_fresh_process(invoice_pdf: bytes, tmp_path: Path) -> None:
    source = tmp_path / "invoice.pdf"
    source.write_bytes(invoice_pdf)
    script = (
        "import hashlib, sys\n"
        "from pathlib import Path\n"
        "from digital_mailroom.tools.synth.degrade import pdf_to_image\n"
        "pdf = Path(sys.argv[1]).read_bytes()\n"
        "for profile in ('scan', 'phone', 'phone_hard'):\n"
        "    print(hashlib.sha256(pdf_to_image(pdf, seed=5, profile=profile)).hexdigest())\n"
    )
    result = subprocess.run(  # noqa: S603 - fixed interpreter and script
        [sys.executable, "-c", script, str(source)],
        capture_output=True,
        text=True,
        check=True,
        env={"PYTHONHASHSEED": "123", "PYTHONPATH": ":".join(sys.path)},
    )
    expected = [
        hashlib.sha256(pdf_to_image(invoice_pdf, seed=5, profile=profile)).hexdigest()
        for profile in ("scan", "phone", "phone_hard")
    ]
    assert result.stdout.split() == expected


def test_unknown_profile_names_the_valid_ones(invoice_pdf: bytes) -> None:
    with pytest.raises(ValueError, match="scan, phone"):
        pdf_to_image(invoice_pdf, seed=1, profile="fax")


@pytest.mark.parametrize("data", [b"", b"not a pdf at all"])
def test_invalid_pdf_is_rejected(data: bytes) -> None:
    with pytest.raises(ValueError, match="not a readable PDF"):
        pdf_to_image(data, seed=1)


def test_pdf_with_two_pages_is_rejected() -> None:
    two_pages = INVOICE_HTML.replace(
        "</body>", '<p style="page-break-before: always">Strona 2</p></body>'
    )
    pdf = _pdf(two_pages)
    with pytest.raises(ValueError, match="got 2 pages"):
        pdf_to_image(pdf, seed=1)


def test_pdf_without_pages_is_rejected() -> None:
    document = pypdfium2.PdfDocument.new()
    document.new_page(595, 842)
    document.del_page(0)
    buffer = io.BytesIO()
    try:
        document.save(buffer)
    finally:
        document.close()
    assert b"/Count 0" in buffer.getvalue()
    # PDFium itself refuses to open a page-less document; either way it is a ValueError.
    with pytest.raises(ValueError, match="PDF"):
        pdf_to_image(buffer.getvalue(), seed=1)


# ------------------------------------------------------------------ drawn parameters


@pytest.mark.parametrize("profile", IMAGE_PROFILES)
def test_with_params_gives_the_same_bytes_as_pdf_to_image(invoice_pdf: bytes, profile: str) -> None:
    jpeg, params = pdf_to_image_with_params(invoice_pdf, seed=11, profile=profile)
    assert jpeg == pdf_to_image(invoice_pdf, seed=11, profile=profile)
    assert pdf_to_image_with_params(invoice_pdf, seed=11, profile=profile) == (jpeg, params)
    assert params["profile"] == profile
    assert (params["width"], params["height"]) == _open(jpeg).size


@pytest.mark.parametrize("profile", IMAGE_PROFILES)
@pytest.mark.slow
def test_params_are_flat_json_with_a_fixed_key_set(invoice_pdf: bytes, profile: str) -> None:
    key_sets = set()
    for seed in range(6):
        _, params = pdf_to_image_with_params(invoice_pdf, seed=seed, profile=profile)
        assert json.loads(json.dumps(params, allow_nan=False)) == params
        assert all(isinstance(value, str | int | float | bool) for value in params.values())
        key_sets.add(frozenset(params))
    assert len(key_sets) == 1  # an effect that was skipped still has its key


@pytest.mark.slow
def test_scan_params_are_the_drawn_values_within_the_profile(invoice_pdf: bytes) -> None:
    config = PROFILES["scan"]
    assert isinstance(config, ScanProfile)
    seen_shadow = set()
    for seed in range(12):
        _, params = pdf_to_image_with_params(invoice_pdf, seed=seed, profile="scan")
        assert _within(params["rotation_deg"], config.rotation_deg)
        assert _within(params["blur_radius"], config.blur_radius)
        assert _within(params["noise_sigma"], config.noise_sigma)
        assert params["jpeg_quality"] == config.jpeg.quality
        assert params["dpi"] == config.dpi
        seen_shadow.add(params["edge_shadow"])
        if params["edge_shadow"]:
            assert params["edge_shadow_edge"] in {"left", "right", "top", "bottom"}
        else:
            assert params["edge_shadow_edge"] == "none"
    assert seen_shadow == {True, False}


@pytest.mark.parametrize("profile", ["phone", "phone_hard"])
@pytest.mark.slow
def test_phone_params_are_the_drawn_values_within_the_profile(
    invoice_pdf: bytes, profile: str
) -> None:
    config = PROFILES[profile]
    assert isinstance(config, PhoneProfile)
    desks = {name for name, _colour, _grain in config.desks}
    for seed in range(12):
        _, params = pdf_to_image_with_params(invoice_pdf, seed=seed, profile=profile)
        assert _within(params["rotation_deg"], config.rotation_deg)
        assert _within(params["keystone_vertical"], config.keystone)
        assert _within(params["keystone_horizontal"], config.keystone)
        assert _within(params["blur_radius"], config.blur_radius)
        assert _within(params["noise_sigma"], config.noise_sigma)
        assert params["desk"] in desks
        assert params["jpeg_quality"] == config.jpeg.quality
        assert isinstance(params["hand_shadow"], bool)
        # The recorded page corners lie inside the frame.
        for corner in ("tl", "tr", "br", "bl"):
            assert 0 < float(params[f"corner_{corner}_x"]) < float(params["width"])
            assert 0 < float(params[f"corner_{corner}_y"]) < float(params["height"])


@pytest.mark.slow
def test_phone_rotation_is_counter_clockwise_like_scan(invoice_pdf: bytes) -> None:
    checked = 0
    for seed in range(16):
        _, params = pdf_to_image_with_params(invoice_pdf, seed=seed, profile="phone")
        rotation = float(params["rotation_deg"])
        if abs(rotation) < 1.2:
            continue  # corner jitter could outweigh a small rotation
        # Counter-clockwise: the right ends of the top and bottom edges are higher (smaller
        # y). Keystone tilts those two edges in opposite directions, so their sum cancels it.
        top = float(params["corner_tr_y"]) - float(params["corner_tl_y"])
        bottom = float(params["corner_br_y"]) - float(params["corner_bl_y"])
        assert (top + bottom < 0) == (rotation > 0)
        checked += 1
    assert checked >= 2


def test_phone_is_gentler_than_phone_hard() -> None:
    phone, hard = PROFILES["phone"], PROFILES["phone_hard"]
    assert isinstance(phone, PhoneProfile)
    assert isinstance(hard, PhoneProfile)
    assert max(map(abs, phone.rotation_deg)) <= 2.5 < max(map(abs, hard.rotation_deg))
    assert max(map(abs, phone.keystone)) <= 0.03 < max(map(abs, hard.keystone))
    assert phone.blur_radius[1] < hard.blur_radius[1]
    assert phone.noise_sigma[1] < hard.noise_sigma[1]


# ------------------------------------------------------------------- input validation


def test_str_and_path_are_never_read_from_disk(invoice_pdf: bytes, tmp_path: Path) -> None:
    source = tmp_path / "invoice.pdf"
    source.write_bytes(invoice_pdf)
    for value in (str(source), source):
        with pytest.raises(TypeError, match="bytes-like"):
            pdf_to_image(value, seed=1)  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="bytes-like"):
            pdf_to_image_with_params(value, seed=1)  # type: ignore[arg-type]


def test_bytearray_and_memoryview_give_the_same_image(invoice_pdf: bytes) -> None:
    expected = pdf_to_image(invoice_pdf, seed=3, profile="phone")
    assert pdf_to_image(bytearray(invoice_pdf), seed=3, profile="phone") == expected
    assert pdf_to_image(memoryview(invoice_pdf), seed=3, profile="phone") == expected


@pytest.mark.parametrize("seed", [-1, -5, -(2**70)])
def test_negative_seed_is_rejected(invoice_pdf: bytes, seed: int) -> None:
    # random.Random(-5) == random.Random(5): accepting it would make two seeds one image.
    with pytest.raises(ValueError, match="seed must be >= 0"):
        pdf_to_image(invoice_pdf, seed=seed)


@pytest.mark.parametrize("seed", [1.0, "1", None, True])
def test_non_int_seed_is_a_type_error(invoice_pdf: bytes, seed: object) -> None:
    with pytest.raises(TypeError, match="seed must be an int"):
        pdf_to_image(invoice_pdf, seed=seed)  # type: ignore[arg-type]


# ------------------------------------------------------------------------ robustness


def _blank_pdf(width_pt: float, height_pt: float) -> bytes:
    document = pypdfium2.PdfDocument.new()
    document.new_page(width_pt, height_pt)
    buffer = io.BytesIO()
    try:
        document.save(buffer)
    finally:
        document.close()
    return buffer.getvalue()


def test_huge_page_is_rejected_before_rendering() -> None:
    # 200 x 200 in at 200 dpi would be a 1.6 GP bitmap.
    with pytest.raises(ValueError, match="too large to render"):
        pdf_to_image(_blank_pdf(14400, 14400), seed=1, profile="scan")
    assert MAX_RENDER_PIXELS == 40_000_000


def test_tiny_page_is_rejected_by_scan() -> None:
    # 2 x 2 pt at 200 dpi is 6 x 6 px (the phone profile scales a page up to its canvas).
    with pytest.raises(ValueError, match="too small to render"):
        pdf_to_image(_blank_pdf(2, 2), seed=1, profile="scan")


@pytest.mark.parametrize("profile", IMAGE_PROFILES)
def test_extremely_narrow_page_is_rejected(profile: str) -> None:
    with pytest.raises(ValueError, match="too small to render"):
        pdf_to_image(_blank_pdf(1, 14000), seed=1, profile=profile)


def test_render_time_pdfium_error_is_a_value_error(
    invoice_pdf: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken_render(*_args: object, **_kwargs: object) -> None:
        raise pypdfium2.PdfiumError("simulated render failure")

    monkeypatch.setattr(pypdfium2.PdfPage, "render", broken_render)
    with pytest.raises(ValueError, match="cannot render the PDF page"):
        pdf_to_image(invoice_pdf, seed=1)


@pytest.mark.parametrize(
    "change",
    [
        {"keystone": (-0.5, 0.2)},
        {"offset": (-0.1, 0.45)},
        {"corner_jitter": 0.1},
        {"corner_jitter": -0.01},
        {"page_fill": (0.5, 1.2)},
    ],
)
def test_phone_profile_rejects_geometry_that_cannot_fit(change: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="must"):
        dataclasses.replace(PROFILES["phone_hard"], **change)  # type: ignore[arg-type]


def test_convexity_check_catches_a_folded_quad() -> None:
    square = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
    bow_tie = [(0.0, 0.0), (10.0, 0.0), (0.0, 10.0), (10.0, 10.0)]
    collapsed = [(0.0, 0.0), (10.0, 0.0), (20.0, 0.0), (0.0, 10.0)]
    assert degrade._is_convex(square)
    assert not degrade._is_convex(bow_tie)
    assert not degrade._is_convex(collapsed)


def test_drop_shadow_does_not_wrap_around_the_frame() -> None:
    # A page touching the bottom edge: a wrapping shift would darken the top rows.
    size = (200, 200)
    mask = Image.new("L", size, 0)
    mask.paste(255, (0, 150, 200, 200))
    scene = Image.new("RGB", size, (200, 200, 200))
    config = PROFILES["phone"]
    assert isinstance(config, PhoneProfile)
    params: dict[str, str | float | bool] = {}
    shadowed = degrade._drop_shadow(scene, mask, random.Random(0), config, params)
    assert int(params["page_shadow_dy"]) > 0
    top = shadowed.crop((0, 0, 200, 40)).convert("L")
    assert ImageStat.Stat(top).extrema[0] == (200, 200)


def _within(value: object, bounds: tuple[float, float]) -> bool:
    assert isinstance(value, int | float)
    return bounds[0] <= value <= bounds[1]
