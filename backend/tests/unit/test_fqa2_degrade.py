"""Final-pass gap tests for `degrade`: params vs bytes, ranges, scene sharing between
`phone` and `phone_hard`, input validation and the render-size guard."""

import io
import json
import time
from pathlib import Path

import pypdfium2
import pytest

from digital_mailroom.tools.synth.degrade import (
    IMAGE_PROFILES,
    MAX_RENDER_PIXELS,
    PROFILES,
    PhoneProfile,
    ScanProfile,
    pdf_to_image,
    pdf_to_image_with_params,
)
from digital_mailroom.tools.synth.records import generate_invoice_records
from digital_mailroom.tools.synth.render_pdf import render_invoice_pdf

SEEDS = (0, 1, 2, 7, 1234, 2**40 + 5)
RANGE_SEEDS = range(0, 30)


@pytest.fixture(scope="module")
def pdf() -> bytes:
    return render_invoice_pdf(generate_invoice_records(count=2)[1])


@pytest.fixture(scope="module")
def drawn(pdf: bytes) -> dict[str, list[dict[str, str | float | bool]]]:
    """Params for RANGE_SEEDS of every profile (rendered once for the whole module)."""
    return {
        profile: [pdf_to_image_with_params(pdf, seed=s, profile=profile)[1] for s in RANGE_SEEDS]
        for profile in IMAGE_PROFILES
    }


def _blank_pdf(width_pt: float, height_pt: float) -> bytes:
    document = pypdfium2.PdfDocument.new()
    document.new_page(width_pt, height_pt)
    buffer = io.BytesIO()
    try:
        document.save(buffer)
    finally:
        document.close()
    return buffer.getvalue()


def _num(value: object) -> float:
    assert isinstance(value, int | float) and not isinstance(value, bool), value
    return float(value)


def _within(value: object, bounds: tuple[float, float], slack: float = 1e-9) -> bool:
    return bounds[0] - slack <= _num(value) <= bounds[1] + slack


# ------------------------------------------------------- params vs bytes


@pytest.mark.parametrize("profile", IMAGE_PROFILES)
@pytest.mark.slow
def test_with_params_bytes_equal_pdf_to_image_across_seeds(pdf: bytes, profile: str) -> None:
    for seed in SEEDS:
        jpeg, params = pdf_to_image_with_params(pdf, seed=seed, profile=profile)
        assert jpeg == pdf_to_image(pdf, seed=seed, profile=profile), seed
        assert params["profile"] == profile


@pytest.mark.parametrize("profile", IMAGE_PROFILES)
@pytest.mark.slow
def test_params_survive_a_strict_json_round_trip_unchanged(
    drawn: dict[str, list[dict[str, str | float | bool]]], profile: str
) -> None:
    for params in drawn[profile]:
        text = json.dumps(params, allow_nan=False, sort_keys=True)
        assert json.loads(text) == params
        for key, value in params.items():
            assert isinstance(key, str)
            assert type(value) in (str, int, float, bool), (key, value)


def test_params_dicts_are_independent_between_calls(pdf: bytes) -> None:
    _, first = pdf_to_image_with_params(pdf, seed=3, profile="phone")
    first["profile"] = "tampered"
    _, second = pdf_to_image_with_params(pdf, seed=3, profile="phone")
    assert second["profile"] == "phone"


# ------------------------------------------------------- documented ranges


@pytest.mark.slow
def test_scan_params_stay_inside_the_documented_ranges(
    drawn: dict[str, list[dict[str, str | float | bool]]],
) -> None:
    config = PROFILES["scan"]
    assert isinstance(config, ScanProfile)
    for p in drawn["scan"]:
        assert _within(p["rotation_deg"], config.rotation_deg)
        assert _within(p["gamma"], config.gamma)
        assert _within(p["blur_radius"], config.blur_radius)
        assert _within(p["noise_sigma"], config.noise_sigma)
        assert _within(p["ink_level"], config.ink_level, slack=1)
        assert _within(p["dust_specks"], (float(config.specks[0]), float(config.specks[1])))
        assert float(_num(p["dust_specks"])).is_integer()
        assert p["dpi"] == config.dpi == 200
        assert p["jpeg_quality"] == config.jpeg.quality
        for channel in ("paper_r", "paper_g", "paper_b"):
            assert 0 <= _num(p[channel]) <= 255
        assert _num(p["paper_r"]) <= config.paper_level[1] + config.paper_warmth[1] * 0.15 + 1
        assert _num(p["paper_b"]) >= config.paper_level[0] - config.paper_warmth[1] - 1
        if p["edge_shadow"]:
            assert _within(p["edge_shadow_strength"], config.edge_shadow_strength)
            assert _num(p["edge_shadow_width_px"]) >= 2
            assert p["edge_shadow_edge"] in {"left", "right", "top", "bottom"}
        else:
            assert p["edge_shadow_strength"] == 0.0
            assert p["edge_shadow_width_px"] == 0.0
            assert p["edge_shadow_edge"] == "none"
        assert _num(p["width"]) > 1000 and _num(p["height"]) > 1000


@pytest.mark.parametrize("profile", ["phone", "phone_hard"])
@pytest.mark.slow
def test_phone_params_stay_inside_the_documented_ranges(
    drawn: dict[str, list[dict[str, str | float | bool]]], profile: str
) -> None:
    config = PROFILES[profile]
    assert isinstance(config, PhoneProfile)
    desks = {name: grain for name, _colour, grain in config.desks}
    for p in drawn[profile]:
        assert (p["width"], p["height"]) == config.canvas
        assert _within(p["page_fill"], config.page_fill)
        assert _within(p["rotation_deg"], config.rotation_deg)
        assert _within(p["keystone_vertical"], config.keystone)
        assert _within(p["keystone_horizontal"], config.keystone)
        assert _within(p["offset_x"], config.offset)
        assert _within(p["offset_y"], config.offset)
        assert _within(p["gamma"], config.gamma)
        assert _within(p["blur_radius"], config.blur_radius)
        assert _within(p["noise_sigma"], config.noise_sigma)
        assert _within(p["chroma_sigma"], config.chroma_sigma)
        assert _within(p["ink_level"], config.ink_level, slack=1)
        assert _within(p["page_shadow"], config.page_shadow)
        assert _within(p["vignette"], config.vignette)
        assert _within(p["light_gradient"], config.light_gradient)
        assert _within(p["exposure"], config.exposure)
        for gain, bounds in zip(
            ("light_gain_r", "light_gain_g", "light_gain_b"), config.warm_cast, strict=True
        ):
            assert _within(p[gain], bounds)
        assert 0 < _num(p["page_scale"]) <= 1.0 + 1e-9
        assert 0 <= _num(p["light_direction_deg"]) < 360 + 1e-9
        assert _within(p["page_shadow_dx"], (-6, 6))
        assert _within(p["page_shadow_dy"], (2, 10))
        assert p["jpeg_quality"] == config.jpeg.quality
        assert p["desk"] in desks
        if desks[str(p["desk"])] > 0:
            assert p["desk_grain_axis"] in {"x", "y"}
        else:
            assert p["desk_grain_axis"] == "none"
        if p["hand_shadow"]:
            assert _within(p["hand_shadow_strength"], config.hand_shadow_strength)
        else:
            assert p["hand_shadow_strength"] == 0.0


@pytest.mark.slow
def test_paper_colour_and_ink_never_invert_the_page(
    drawn: dict[str, list[dict[str, str | float | bool]]],
) -> None:
    for profile in IMAGE_PROFILES:
        for p in drawn[profile]:
            assert _num(p["ink_level"]) < min(_num(p[c]) for c in ("paper_r", "paper_g", "paper_b"))


def test_phone_hard_is_stronger_by_profile_not_by_accident() -> None:
    phone, hard = PROFILES["phone"], PROFILES["phone_hard"]
    assert isinstance(phone, PhoneProfile)
    assert isinstance(hard, PhoneProfile)
    for name in ("rotation_deg", "keystone", "blur_radius", "noise_sigma", "chroma_sigma"):
        low, high = getattr(phone, name), getattr(hard, name)
        assert max(map(abs, high)) > max(map(abs, low)), name
    assert hard.jpeg.quality < phone.jpeg.quality


# ------------------------------------------------------- one seed, one scene


@pytest.mark.slow
def test_phone_and_phone_hard_share_the_scene_for_a_seed(
    drawn: dict[str, list[dict[str, str | float | bool]]],
) -> None:
    for phone, hard in zip(drawn["phone"], drawn["phone_hard"], strict=True):
        assert phone["desk"] == hard["desk"]
        assert phone["desk_grain_axis"] == hard["desk_grain_axis"]
        assert phone["light_direction_deg"] == hard["light_direction_deg"]
        assert phone["page_shadow_dx"] == hard["page_shadow_dx"]
        assert phone["page_shadow_dy"] == hard["page_shadow_dy"]
        # The same uniform draw (a 0..1 position) in each profile's own range.
        assert phone["page_shadow"] == hard["page_shadow"]
        if phone["hand_shadow"]:  # same draw, higher threshold in phone_hard
            assert hard["hand_shadow"]


@pytest.mark.slow
def test_the_scene_varies_across_seeds(
    drawn: dict[str, list[dict[str, str | float | bool]]],
) -> None:
    assert len({p["desk"] for p in drawn["phone"]}) >= 3
    assert {p["hand_shadow"] for p in drawn["phone"]} == {True, False}
    assert len({p["light_direction_deg"] for p in drawn["phone"]}) == len(RANGE_SEEDS)


@pytest.mark.slow
def test_strength_scales_with_the_profile_for_one_seed(
    drawn: dict[str, list[dict[str, str | float | bool]]],
) -> None:
    for phone, hard in zip(drawn["phone"], drawn["phone_hard"], strict=True):
        assert abs(_num(phone["rotation_deg"])) <= 2.0 + 1e-9
        assert abs(_num(hard["rotation_deg"])) <= 4.0 + 1e-9
        # Same draw, wider range: the hard value is the phone value scaled by the ranges.
        assert _num(hard["rotation_deg"]) == pytest.approx(2 * _num(phone["rotation_deg"]))
        assert _num(hard["keystone_vertical"]) == pytest.approx(
            2.5 * _num(phone["keystone_vertical"])
        )


# ------------------------------------------------------- input validation


def test_str_and_path_input_is_a_type_error_and_never_touches_the_disk(
    pdf: bytes, tmp_path: Path
) -> None:
    source = tmp_path / "invoice.pdf"
    source.write_bytes(pdf)
    for value in (str(source), source, str(source).encode().decode()):
        for func in (pdf_to_image, pdf_to_image_with_params):
            with pytest.raises(TypeError):
                func(value, seed=1)  # type: ignore[arg-type]
    for bad in (None, 5, [pdf], io.BytesIO(pdf)):
        with pytest.raises(TypeError):
            pdf_to_image(bad, seed=1)  # type: ignore[arg-type]


@pytest.mark.parametrize("profile", IMAGE_PROFILES)
@pytest.mark.parametrize("seed", [-1, -2, -(2**64)])
def test_negative_seed_is_a_value_error_for_every_profile(
    pdf: bytes, profile: str, seed: int
) -> None:
    with pytest.raises(ValueError, match="seed"):
        pdf_to_image(pdf, seed=seed, profile=profile)
    with pytest.raises(ValueError, match="seed"):
        pdf_to_image_with_params(pdf, seed=seed, profile=profile)


def test_negative_and_positive_seeds_never_alias(pdf: bytes) -> None:
    assert pdf_to_image(pdf, seed=5) != pdf_to_image(pdf, seed=6)
    with pytest.raises(ValueError):
        pdf_to_image(pdf, seed=-5)


def test_seed_zero_is_valid(pdf: bytes) -> None:
    jpeg, params = pdf_to_image_with_params(pdf, seed=0, profile="phone")
    assert jpeg.startswith(b"\xff\xd8")
    assert params["profile"] == "phone"


# ------------------------------------------------------- render-size guard


def test_page_over_the_pixel_limit_is_refused_fast_and_before_allocation() -> None:
    side_pt = 2300.0  # at 200 dpi: 6389 px per side, 40.8 MP > MAX_RENDER_PIXELS
    assert (side_pt * 200 / 72) ** 2 > MAX_RENDER_PIXELS
    huge = _blank_pdf(side_pt, side_pt)
    pdf_to_image(_blank_pdf(100, 100), seed=1)  # warm-up (library initialisation)
    started = time.perf_counter()
    for _ in range(5):
        with pytest.raises(ValueError, match="too large to render"):
            pdf_to_image(huge, seed=1, profile="scan")
    per_call = (time.perf_counter() - started) / 5
    # Rendering 40 MP takes seconds; the refusal only reads the page size.
    assert per_call < 0.25, per_call


def test_the_largest_pdf_page_is_refused_fast() -> None:
    huge = _blank_pdf(14400, 14400)  # PDF's own maximum, 1.6 GP at 200 dpi
    started = time.perf_counter()
    with pytest.raises(ValueError, match="too large to render"):
        pdf_to_image_with_params(huge, seed=1, profile="scan")
    assert time.perf_counter() - started < 1.0


def test_a_page_just_under_the_limit_is_not_refused_for_size() -> None:
    # 1600 x 1600 pt at 200 dpi = 4444 px per side = 19.8 MP: renders (slow-ish but valid).
    side_pt = 1600.0
    assert (side_pt * 200 / 72) ** 2 < MAX_RENDER_PIXELS
    jpeg = pdf_to_image(_blank_pdf(side_pt, side_pt), seed=1, profile="scan")
    assert jpeg.startswith(b"\xff\xd8")


@pytest.mark.parametrize("profile", ["phone", "phone_hard"])
def test_phone_profiles_scale_any_page_to_the_canvas(profile: str) -> None:
    # The phone photo has a fixed canvas, so a huge page is rendered at canvas scale.
    started = time.perf_counter()
    _, params = pdf_to_image_with_params(_blank_pdf(14400, 14400), seed=1, profile=profile)
    assert (params["width"], params["height"]) == (1500, 2000)
    assert time.perf_counter() - started < 10
