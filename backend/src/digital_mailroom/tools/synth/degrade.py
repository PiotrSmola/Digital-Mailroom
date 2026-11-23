"""Turn a one-page PDF into a JPEG that looks like a flatbed scan or a phone photo.

Only runtime dependencies (`pypdfium2`, `pillow`), so the pipeline can reuse it. Every
random choice comes from `random.Random(seed)`, noise is built from that generator's bytes
(never `Image.effect_noise`, whose C RNG is unseeded) and the JPEG is saved with fixed
parameters and no metadata besides the JFIF header.

Determinism: the same `(pdf, seed, profile)` gives the same bytes for one build, i.e. the
same `uv.lock`, base image and CPU architecture. Across builds the bytes may differ: the
PDFium rasteriser, Pillow's resampling, the libjpeg-turbo bundled with Pillow and the C
math library all take part. The random draws are consumed in a fixed order, so adding,
removing or reordering a draw changes every image drawn after it (and usually all of
them); treat such a change like a change of the profile itself.

The look of each profile is a small frozen config (`ScanProfile`, `PhoneProfile`); ranges
are `(low, high)` pairs sampled uniformly per image. `pdf_to_image_with_params` also
returns the values that were drawn, so a manifest can record them.

Profiles and how many of 29 key tokens (NIP, account number, amounts, dates, Polish words)
Tesseract 5 (`-l pol`, default `--psm 3`) reads exactly from the A4 invoice page of the
unit tests (the clean 200 dpi render: 29/29). Mean and worst seed, seeds 1-12 / 1-72:

- `scan`: flatbed scan at 200 dpi, rotation up to 1.5 deg. 28.3 (28) / 28.4 (27).
- `phone`: everyday phone photo of a page on a desk: rotation up to 2 deg, keystone up to
  2 %, warm uneven light, phone sharpening. 26.8 (25) / 26.3 (21).
- `phone_hard`: a careless photo for the stage-7 evaluation: rotation up to 4 deg,
  keystone up to 5 %, more blur and noise. 21.3 (13) / 18.8 (0).

What Tesseract misses is mostly whole cells of the ruled item table (its layout analysis
drops them); the text stays legible to a person. Fields lost that way are expected to
come out `uncertain` and go to a human, which is the point of `phone_hard`.
`phone` and `phone_hard` consume the same draws in the same order, so one seed gives the
same scene (desk, light direction, ...) in both, with stronger values in `phone_hard`.
"""

from __future__ import annotations

import io
import math
import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

import pypdfium2
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageStat

type Range = tuple[float, float]
type RGB = tuple[int, int, int]
type Params = dict[str, str | float | bool]

_POINTS_PER_INCH: Final = 72.0
# Largest page bitmap rendered (pixels); A4 at 200 dpi is 3.9 MP, A0 at 200 dpi is 46 MP.
MAX_RENDER_PIXELS: Final = 40_000_000
# Smallest rendered page side (pixels); below that the degradations have nothing to work on.
MIN_RENDER_SIDE: Final = 16


@dataclass(frozen=True, slots=True)
class JpegSettings:
    """Fixed JPEG save parameters (no random choice here, so outputs stay comparable)."""

    quality: int
    subsampling: int = 2  # 4:2:0, what scanners and phones write
    dpi: int = 72  # written to the JFIF header only


@dataclass(frozen=True, slots=True)
class ScanProfile:
    """Flatbed scan: the page fills the image, slightly rotated, tinted and noisy."""

    dpi: int
    rotation_deg: Range  # rotation, counter-clockwise; paper-coloured fill in the corners
    paper_level: Range  # brightness of the paper (white maps to it)
    paper_warmth: Range  # how much blue (and a little green) the paper loses
    ink_level: Range  # brightness of the darkest ink (black maps to it)
    gamma: Range  # midtone curve; > 1 darkens greys, < 1 lightens them
    edge_shadow_probability: float  # chance of a darker band along one page edge
    edge_shadow_width: Range  # band width as a fraction of the shorter page side
    edge_shadow_strength: Range  # darkening at the very edge (0.1 = 10 %)
    specks: tuple[int, int]  # number of small dust specks
    blur_radius: Range  # Gaussian blur radius in pixels
    noise_sigma: Range  # luminance noise, standard deviation in grey levels
    grain_radius: float  # blur of the noise itself, so grain is not single pixels
    jpeg: JpegSettings


@dataclass(frozen=True, slots=True)
class PhoneProfile:
    """Phone photo: the page lies on a desk, in perspective, under uneven warm light."""

    canvas: tuple[int, int]  # output size for a portrait page (swapped for landscape)
    page_fill: Range  # the page's longer side as a fraction of the canvas's longer side
    rotation_deg: Range  # rotation of the page in the frame, counter-clockwise
    keystone: Range  # shrink of one edge against the opposite one (camera tilt)
    corner_jitter: float  # extra random shift per corner, fraction of the page height
    offset: Range  # shift of the page centre, fraction of the canvas size
    paper_level: Range
    paper_warmth: Range
    ink_level: Range
    gamma: Range
    desks: Sequence[tuple[str, RGB, float]]  # name, desk colour, wood-grain strength
    page_shadow: Range  # darkening of the desk under the page edge
    vignette: Range  # light falloff towards the corners
    light_gradient: Range  # brighter on one side than the other
    hand_shadow_probability: float  # chance of a soft shadow (hand, phone) on the scene
    hand_shadow_strength: Range
    warm_cast: tuple[Range, Range, Range]  # per-channel gain of the light (R, G, B)
    exposure: Range  # brightness of the brightest spot of the light
    blur_radius: Range
    sharpen_percent: int  # phone-style unsharp mask after the blur (0 = off)
    noise_sigma: Range
    chroma_sigma: Range  # low-resolution colour noise
    grain_radius: float
    jpeg: JpegSettings

    def __post_init__(self) -> None:
        # Cheap limits that keep the page geometry sane for stronger (stage-7) settings.
        if not all(abs(k) < 0.5 for k in self.keystone):
            raise ValueError("keystone must stay within (-0.5, 0.5)")
        if not all(abs(o) < 0.45 for o in self.offset):
            raise ValueError("offset must stay within (-0.45, 0.45)")
        if not 0 <= self.corner_jitter < 0.1:
            raise ValueError("corner_jitter must be in [0, 0.1)")
        if not all(0 < f <= 1 for f in self.page_fill):
            raise ValueError("page_fill must be in (0, 1]")


type Profile = ScanProfile | PhoneProfile

_DESKS: Final[tuple[tuple[str, RGB, float], ...]] = (
    ("light oak", (168, 128, 88), 1.0),
    ("walnut", (112, 76, 52), 1.0),
    ("grey laminate", (138, 138, 134), 0.15),
    ("dark desk", (72, 74, 78), 0.1),
    ("beige laminate", (196, 186, 168), 0.35),
)

PROFILES: Final[Mapping[str, Profile]] = {
    "scan": ScanProfile(
        dpi=200,
        rotation_deg=(-1.5, 1.5),
        paper_level=(236.0, 249.0),
        paper_warmth=(1.0, 8.0),
        ink_level=(14.0, 38.0),
        gamma=(0.9, 1.15),
        edge_shadow_probability=0.5,
        edge_shadow_width=(0.008, 0.025),
        edge_shadow_strength=(0.06, 0.18),
        specks=(0, 10),
        blur_radius=(0.45, 0.8),
        noise_sigma=(2.5, 4.5),
        grain_radius=0.6,
        jpeg=JpegSettings(quality=85, dpi=200),
    ),
    # Everyday phone photo: held roughly square to the page, decent light, the phone's own
    # sharpening. Calibrated against Tesseract (see the module docstring); a stronger
    # rotation or keystone mostly breaks Tesseract's layout analysis of ruled tables.
    "phone": PhoneProfile(
        canvas=(1500, 2000),
        page_fill=(0.82, 0.9),
        rotation_deg=(-2.0, 2.0),
        keystone=(-0.02, 0.02),
        corner_jitter=0.006,
        offset=(-0.025, 0.025),
        paper_level=(238.0, 252.0),
        paper_warmth=(0.0, 6.0),
        ink_level=(26.0, 50.0),
        gamma=(0.9, 1.1),
        desks=_DESKS,
        page_shadow=(0.25, 0.45),
        vignette=(0.1, 0.25),
        light_gradient=(0.04, 0.12),
        hand_shadow_probability=0.35,
        hand_shadow_strength=(0.06, 0.15),
        warm_cast=((0.99, 1.0), (0.96, 0.99), (0.86, 0.95)),
        exposure=(0.93, 1.0),
        blur_radius=(0.5, 0.75),
        sharpen_percent=70,
        noise_sigma=(2.5, 4.0),
        chroma_sigma=(0.6, 1.4),
        grain_radius=0.7,
        jpeg=JpegSettings(quality=80, dpi=72),
    ),
    # Careless photo (the first `phone` calibration), kept for the stage-7 evaluation.
    "phone_hard": PhoneProfile(
        canvas=(1500, 2000),
        page_fill=(0.82, 0.9),
        rotation_deg=(-4.0, 4.0),
        keystone=(-0.05, 0.05),
        corner_jitter=0.012,
        offset=(-0.025, 0.025),
        paper_level=(238.0, 252.0),
        paper_warmth=(0.0, 6.0),
        ink_level=(30.0, 58.0),
        gamma=(0.9, 1.1),
        desks=_DESKS,
        page_shadow=(0.25, 0.45),
        vignette=(0.12, 0.3),
        light_gradient=(0.04, 0.16),
        hand_shadow_probability=0.4,
        hand_shadow_strength=(0.08, 0.2),
        warm_cast=((0.99, 1.0), (0.96, 0.99), (0.86, 0.95)),
        exposure=(0.93, 1.0),
        blur_radius=(0.8, 1.2),
        sharpen_percent=45,
        noise_sigma=(3.5, 6.0),
        chroma_sigma=(1.0, 2.2),
        grain_radius=0.7,
        jpeg=JpegSettings(quality=78, dpi=72),
    ),
}

IMAGE_PROFILES: Final[tuple[str, ...]] = tuple(PROFILES)


def pdf_to_image(pdf: bytes | bytearray | memoryview, *, seed: int, profile: str = "scan") -> bytes:
    """Rasterise page 1 of a one-page PDF and degrade it as `profile`; returns JPEG bytes.

    Same as `pdf_to_image_with_params(...)[0]`; see there for the errors raised.
    """
    jpeg, _params = pdf_to_image_with_params(pdf, seed=seed, profile=profile)
    return jpeg


def pdf_to_image_with_params(
    pdf: bytes | bytearray | memoryview, *, seed: int, profile: str = "scan"
) -> tuple[bytes, Params]:
    """Like `pdf_to_image`, plus the values drawn for this image (JSON-safe, flat).

    The keys are fixed per profile kind; an effect that was not applied keeps its key with
    a neutral value (`False`, `0.0`, `"none"`). Angles are in degrees, counter-clockwise.

    Raises `TypeError` when `pdf` is not bytes-like (a `str` or `Path` is never read from
    disk) or `seed` is not an int, and `ValueError` for an unknown profile, a negative
    seed, data that is not a readable PDF, a page count other than one, a page too large
    or too small to render, or a profile whose geometry does not fit the frame.
    """
    config = PROFILES.get(profile)
    if config is None:
        raise ValueError(f"unknown image profile {profile!r}; valid: {', '.join(IMAGE_PROFILES)}")
    if not isinstance(pdf, bytes | bytearray | memoryview):
        raise TypeError(f"pdf must be bytes-like, got {type(pdf).__name__}")
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise TypeError(f"seed must be an int, got {type(seed).__name__}")
    if seed < 0:
        # random.Random(-n) is random.Random(n): two seeds would give one image.
        raise ValueError(f"seed must be >= 0, got {seed}")
    data = bytes(pdf)  # a private copy: PDFium reads it, nothing can change the caller's
    rng = random.Random(seed)
    params: Params = {"profile": profile}
    if isinstance(config, ScanProfile):
        image = _scan(data, config, rng, params)
    else:
        image = _phone(data, config, rng, params)
    params["jpeg_quality"] = config.jpeg.quality
    params["width"], params["height"] = image.size
    return _encode_jpeg(image, config.jpeg), params


# ------------------------------------------------------------------------- profiles


def _scan(pdf: bytes, config: ScanProfile, rng: random.Random, params: Params) -> Image.Image:
    angle = _uniform(rng, config.rotation_deg)
    paper, ink = _paper_and_ink(rng, config.paper_level, config.paper_warmth, config.ink_level)
    gamma = _uniform(rng, config.gamma)
    blur = _uniform(rng, config.blur_radius)
    sigma = _uniform(rng, config.noise_sigma)
    params.update(
        rotation_deg=angle,
        paper_r=paper[0],
        paper_g=paper[1],
        paper_b=paper[2],
        ink_level=ink,
        gamma=gamma,
        blur_radius=blur,
        noise_sigma=sigma,
        dpi=config.dpi,
    )

    image = _render_page(pdf, lambda _w, _h: config.dpi / _POINTS_PER_INCH)
    # Rotate on white, so the uncovered corners take the paper colour in the next step.
    image = image.rotate(
        angle, resample=Image.Resampling.BICUBIC, fillcolor=(255, 255, 255), expand=False
    )
    image = image.point(_levels_lut(paper, ink, gamma))

    params.update(edge_shadow=False, edge_shadow_edge="none")
    params.update(edge_shadow_width_px=0.0, edge_shadow_strength=0.0)
    if rng.random() < config.edge_shadow_probability:
        image = _edge_shadow(image, rng, config, params)
    image = _dust(image, rng, config.specks, params)
    image = image.filter(ImageFilter.GaussianBlur(blur))
    return _add_noise(image, rng, sigma, config.grain_radius, chroma_sigma=0.0)


def _phone(pdf: bytes, config: PhoneProfile, rng: random.Random, params: Params) -> Image.Image:
    fill = _uniform(rng, config.page_fill)
    paper, ink = _paper_and_ink(rng, config.paper_level, config.paper_warmth, config.ink_level)
    gamma = _uniform(rng, config.gamma)
    blur = _uniform(rng, config.blur_radius)
    sigma = _uniform(rng, config.noise_sigma)
    chroma = _uniform(rng, config.chroma_sigma)
    params.update(
        page_fill=fill,
        paper_r=paper[0],
        paper_g=paper[1],
        paper_b=paper[2],
        ink_level=ink,
        gamma=gamma,
        blur_radius=blur,
        noise_sigma=sigma,
        chroma_sigma=chroma,
    )

    canvas_size = config.canvas

    def scale_for(width_pt: float, height_pt: float) -> float:
        # A landscape page is photographed in landscape: swap the canvas.
        nonlocal canvas_size
        if width_pt > height_pt:
            canvas_size = (config.canvas[1], config.canvas[0])
        return fill * min(canvas_size[0] / width_pt, canvas_size[1] / height_pt)

    page = _render_page(pdf, scale_for)
    page = page.point(_levels_lut(paper, ink, gamma))

    quad = _page_quad(rng, config, page.size, canvas_size, params)
    coefficients = _perspective_coefficients(quad, page.size)
    warped = page.transform(
        canvas_size,
        Image.Transform.PERSPECTIVE,
        coefficients,
        resample=Image.Resampling.BICUBIC,
        fillcolor=(0, 0, 0),
    )
    # Where the page covers the canvas; blurred a little for a soft, not stair-stepped edge.
    mask = (
        Image.new("L", page.size, 255)
        .transform(
            canvas_size,
            Image.Transform.PERSPECTIVE,
            coefficients,
            resample=Image.Resampling.BILINEAR,
            fillcolor=0,
        )
        .filter(ImageFilter.GaussianBlur(0.7))
    )

    scene = _desk(rng, config, canvas_size, params)
    scene = _drop_shadow(scene, mask, rng, config, params)
    scene.paste(warped, (0, 0), mask)

    scene = _apply_lighting(scene, rng, config, params)
    scene = scene.filter(ImageFilter.GaussianBlur(blur))
    if config.sharpen_percent:
        scene = scene.filter(
            ImageFilter.UnsharpMask(radius=2, percent=config.sharpen_percent, threshold=3)
        )
    return _add_noise(scene, rng, sigma, config.grain_radius, chroma_sigma=chroma)


# ------------------------------------------------------------------------ rendering


def _render_page(pdf: bytes, scale_for: Callable[[float, float], float]) -> Image.Image:
    """Page 1 as an RGB image; `scale_for(width_pt, height_pt)` gives pixels per point."""
    try:
        document = pypdfium2.PdfDocument(pdf)
    except pypdfium2.PdfiumError as error:
        raise ValueError(f"not a readable PDF: {error}") from error
    try:
        page_count = len(document)
        if page_count != 1:
            raise ValueError(f"expected a one-page PDF, got {page_count} pages")
        try:
            page = document[0]
        except pypdfium2.PdfiumError as error:
            raise ValueError(f"not a readable PDF page: {error}") from error
        try:
            # `get_size` already accounts for the page's /Rotate, like the bitmap does.
            width_pt, height_pt = (float(v) for v in page.get_size())
            if not (width_pt > 0 and height_pt > 0):
                raise ValueError(f"page has no area: {width_pt} x {height_pt} pt")
            scale = scale_for(width_pt, height_pt)
            width_px, height_px = math.ceil(width_pt * scale), math.ceil(height_pt * scale)
            if width_px * height_px > MAX_RENDER_PIXELS:
                raise ValueError(
                    f"page too large to render: {width_px} x {height_px} px "
                    f"(limit {MAX_RENDER_PIXELS} px)"
                )
            if min(width_px, height_px) < MIN_RENDER_SIDE:
                raise ValueError(f"page too small to render: {width_px} x {height_px} px")
            try:
                bitmap = page.render(scale=scale)
            except pypdfium2.PdfiumError as error:
                raise ValueError(f"cannot render the PDF page: {error}") from error
            try:
                image: Image.Image = bitmap.to_pil().convert("RGB")
            finally:
                bitmap.close()
        finally:
            page.close()
    finally:
        document.close()
    return image


def _encode_jpeg(image: Image.Image, settings: JpegSettings) -> bytes:
    clean = Image.new("RGB", image.size)  # a fresh image carries no info/EXIF/ICC
    clean.paste(image)
    buffer = io.BytesIO()
    clean.save(
        buffer,
        format="JPEG",
        quality=settings.quality,
        subsampling=settings.subsampling,
        optimize=True,
        progressive=False,
        dpi=(settings.dpi, settings.dpi),
    )
    return buffer.getvalue()


# ----------------------------------------------------------------------- paper, ink


def _paper_and_ink(
    rng: random.Random, level: Range, warmth: Range, ink_level: Range
) -> tuple[RGB, int]:
    base = _uniform(rng, level)
    warm = _uniform(rng, warmth)
    paper = (_clamp(base + warm * 0.15), _clamp(base - warm * 0.35), _clamp(base - warm))
    return paper, _clamp(_uniform(rng, ink_level))


def _levels_lut(paper: RGB, ink: int, gamma: float) -> list[int]:
    """Per-channel LUT (R, G, B concatenated): black to `ink`, white to `paper`."""
    lut: list[int] = []
    for target in paper:
        for value in range(256):
            t = (value / 255.0) ** gamma
            lut.append(_clamp(ink + t * (target - ink)))
    return lut


def _edge_shadow(
    image: Image.Image, rng: random.Random, config: ScanProfile, params: Params
) -> Image.Image:
    """Darker band along one edge, where the paper lifts off the glass."""
    width, height = image.size
    band = max(2, round(_uniform(rng, config.edge_shadow_width) * min(width, height)))
    band = min(band, width, height)
    strength = _uniform(rng, config.edge_shadow_strength)
    edge = rng.choice(("left", "right", "top", "bottom"))
    params.update(
        edge_shadow=True,
        edge_shadow_edge=edge,
        edge_shadow_width_px=float(band),
        edge_shadow_strength=strength,
    )
    # 1-D falloff: darkest at the edge, smooth (quadratic) towards the inside.
    ramp = bytes(_clamp(255 * (1 - strength * (1 - i / band) ** 2)) for i in range(band))
    field = Image.new("L", image.size, 255)
    if edge in ("left", "right"):
        strip = Image.frombytes("L", (band, 1), ramp).resize((band, height))
        if edge == "right":
            strip = strip.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        field.paste(strip, (0 if edge == "left" else width - band, 0))
    else:
        strip = Image.frombytes("L", (1, band), ramp).resize((width, band))
        if edge == "bottom":
            strip = strip.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        field.paste(strip, (0, 0 if edge == "top" else height - band))
    return ImageChops.multiply(image, Image.merge("RGB", (field, field, field)))


def _dust(
    image: Image.Image, rng: random.Random, specks: tuple[int, int], params: Params
) -> Image.Image:
    count = rng.randint(specks[0], specks[1])
    params["dust_specks"] = count
    if count == 0:
        return image
    draw = ImageDraw.Draw(image)
    width, height = image.size
    for _ in range(count):
        x = rng.uniform(0, width)
        y = rng.uniform(0, height)
        radius = rng.uniform(0.6, 1.8)
        grey = rng.randint(90, 170)
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=(grey, grey, grey))
    return image


# ----------------------------------------------------------------------- phone scene


def _page_quad(
    rng: random.Random,
    config: PhoneProfile,
    page_size: tuple[int, int],
    canvas_size: tuple[int, int],
    params: Params,
) -> list[tuple[float, float]]:
    """Where the page corners land on the canvas: TL, TR, BR, BL."""
    width, height = page_size
    half_w, half_h = width / 2, height / 2
    # > 0: top edge shorter than the bottom one (top of the page further from the camera).
    vertical = _uniform(rng, config.keystone)
    # > 0: left edge shorter than the right one (left side further from the camera).
    horizontal = _uniform(rng, config.keystone)
    corners = [
        (-half_w * (1 - vertical), -half_h * (1 - horizontal)),
        (half_w * (1 - vertical), -half_h * (1 + horizontal)),
        (half_w * (1 + vertical), half_h * (1 + horizontal)),
        (-half_w * (1 + vertical), half_h * (1 - horizontal)),
    ]
    jitter = config.corner_jitter * height
    corners = [
        (x + rng.uniform(-jitter, jitter), y + rng.uniform(-jitter, jitter)) for x, y in corners
    ]
    angle_deg = _uniform(rng, config.rotation_deg)
    # Counter-clockwise on screen: the image y axis points down, hence the minus sign.
    angle = -math.radians(angle_deg)
    cos_a, sin_a = math.cos(angle), math.sin(angle)
    corners = [(x * cos_a - y * sin_a, x * sin_a + y * cos_a) for x, y in corners]

    canvas_w, canvas_h = canvas_size
    offset_x, offset_y = _uniform(rng, config.offset), _uniform(rng, config.offset)
    centre_x = canvas_w / 2 + offset_x * canvas_w
    centre_y = canvas_h / 2 + offset_y * canvas_h
    # Keep the whole page in the frame with a small margin: shrink around the centre.
    margin = 0.015 * min(canvas_w, canvas_h)
    limit = 1.0
    for x, y in corners:
        for offset, room_low, room_high in (
            (x, centre_x - margin, canvas_w - margin - centre_x),
            (y, centre_y - margin, canvas_h - margin - centre_y),
        ):
            room = room_high if offset > 0 else room_low
            if room <= 0:
                raise ValueError("phone profile offset leaves no room for the page in the frame")
            if offset != 0 and abs(offset) * limit > room:
                limit = room / abs(offset)
    quad = [(centre_x + x * limit, centre_y + y * limit) for x, y in corners]
    if not _is_convex(quad):
        raise ValueError("degenerate page geometry: keystone or corner jitter too strong")
    params.update(
        keystone_vertical=vertical,
        keystone_horizontal=horizontal,
        rotation_deg=angle_deg,
        offset_x=offset_x,
        offset_y=offset_y,
        page_scale=limit,
    )
    for name, (x, y) in zip(("tl", "tr", "br", "bl"), quad, strict=True):
        params[f"corner_{name}_x"], params[f"corner_{name}_y"] = x, y
    return quad


def _is_convex(quad: Sequence[tuple[float, float]]) -> bool:
    """True when the corners turn the same way at every vertex (no fold, no collapse)."""
    turns = []
    for i in range(len(quad)):
        (ax, ay), (bx, by), (cx, cy) = quad[i], quad[(i + 1) % 4], quad[(i + 2) % 4]
        turns.append((bx - ax) * (cy - by) - (by - ay) * (cx - bx))
    return all(t > 0 for t in turns) or all(t < 0 for t in turns)


def _perspective_coefficients(
    quad: Sequence[tuple[float, float]], page_size: tuple[int, int]
) -> tuple[float, float, float, float, float, float, float, float]:
    """Coefficients mapping canvas pixels back to page pixels (Pillow's PERSPECTIVE)."""
    width, height = page_size
    source = [(0.0, 0.0), (float(width), 0.0), (float(width), float(height)), (0.0, float(height))]
    rows: list[list[float]] = []
    for (x, y), (u, v) in zip(quad, source, strict=True):
        rows.append([x, y, 1.0, 0.0, 0.0, 0.0, -x * u, -y * u, u])
        rows.append([0.0, 0.0, 0.0, x, y, 1.0, -x * v, -y * v, v])
    a, b, c, d, e, f, g, h = _solve(rows)
    return a, b, c, d, e, f, g, h


def _solve(rows: list[list[float]]) -> list[float]:
    """Gaussian elimination with partial pivoting on an augmented n x (n+1) matrix."""
    size = len(rows)
    for col in range(size):
        pivot = max(range(col, size), key=lambda r: abs(rows[r][col]))
        if abs(rows[pivot][col]) < 1e-12:
            raise ValueError("degenerate page geometry")
        rows[col], rows[pivot] = rows[pivot], rows[col]
        for r in range(size):
            if r != col:
                factor = rows[r][col] / rows[col][col]
                rows[r] = [a - factor * b for a, b in zip(rows[r], rows[col], strict=True)]
    return [rows[i][size] / rows[i][i] for i in range(size)]


def _desk(
    rng: random.Random, config: PhoneProfile, size: tuple[int, int], params: Params
) -> Image.Image:
    """A desk-like background: base colour, soft blotches and optional wood grain."""
    name, colour, grain = rng.choice(list(config.desks))
    base = tuple(_clamp(c + rng.uniform(-8, 8)) for c in colour)
    params["desk"] = name
    desk = Image.new("RGB", size, base)
    width, height = size
    blotches = _upscaled_noise(rng, (6, 8), size, amplitude=10.0)
    desk = ImageChops.add(desk, Image.merge("RGB", (blotches, blotches, blotches)), offset=-128)
    params["desk_grain_axis"] = "none"
    if grain > 0:
        # Grain along a random axis: random values on long thin grids, stretched. Two
        # scales (broad bands, fine lines) that also vary along the grain look less regular.
        along_x = rng.random() < 0.5
        params["desk_grain_axis"] = "x" if along_x else "y"
        for cells_along, cells_across, amplitude in ((5, 90, 9.0), (14, 520, 6.0)):
            grid = (cells_along, cells_across) if along_x else (cells_across, cells_along)
            streaks = _upscaled_noise(rng, grid, (width, height), amplitude=amplitude * grain)
            desk = ImageChops.add(
                desk, Image.merge("RGB", (streaks, streaks, streaks)), offset=-128
            )
    return desk


def _drop_shadow(
    scene: Image.Image,
    page_mask: Image.Image,
    rng: random.Random,
    config: PhoneProfile,
    params: Params,
) -> Image.Image:
    """Soft shadow of the page on the desk, slightly offset from the page."""
    strength = _uniform(rng, config.page_shadow)
    shift_x, shift_y = round(rng.uniform(-6, 6)), round(rng.uniform(2, 10))
    params.update(page_shadow=strength, page_shadow_dx=shift_x, page_shadow_dy=shift_y)
    # Translate without wrapping (ImageChops.offset would wrap the mask around the frame).
    moved = Image.new("L", page_mask.size, 0)
    moved.paste(page_mask, (shift_x, shift_y))
    shadow = moved.filter(ImageFilter.GaussianBlur(10))
    shadow = shadow.point([round(v * strength) for v in range(256)])
    dark = Image.new("RGB", scene.size, (0, 0, 0))
    return Image.composite(dark, scene, shadow)


def _apply_lighting(
    scene: Image.Image, rng: random.Random, config: PhoneProfile, params: Params
) -> Image.Image:
    """Uneven, warm room light: vignette, a gradient and maybe a soft shadow blob."""
    width, height = scene.size
    vignette = _uniform(rng, config.vignette)
    gradient = _uniform(rng, config.light_gradient)
    direction = rng.uniform(0, 2 * math.pi)
    grad_x, grad_y = math.cos(direction), math.sin(direction)
    blob: tuple[float, float, float, float] | None = None
    if rng.random() < config.hand_shadow_probability:
        side = rng.uniform(0, 2 * math.pi)
        blob = (
            0.9 * math.cos(side),
            0.9 * math.sin(side),
            rng.uniform(0.35, 0.6),
            _uniform(rng, config.hand_shadow_strength),
        )
    gains = [_uniform(rng, channel) for channel in config.warm_cast]
    exposure = _uniform(rng, config.exposure)
    params.update(
        vignette=vignette,
        light_gradient=gradient,
        light_direction_deg=math.degrees(direction),
        hand_shadow=blob is not None,
        hand_shadow_strength=blob[3] if blob is not None else 0.0,
        light_gain_r=gains[0],
        light_gain_g=gains[1],
        light_gain_b=gains[2],
        exposure=exposure,
    )

    grid_w, grid_h = 48, round(48 * height / width)
    values: list[float] = []
    for j in range(grid_h):
        ny = 2 * (j + 0.5) / grid_h - 1
        for i in range(grid_w):
            nx = 2 * (i + 0.5) / grid_w - 1
            light = 1 - vignette * (nx * nx + ny * ny) / 2 + gradient * (grad_x * nx + grad_y * ny)
            if blob is not None:
                bx, by, radius, depth = blob
                distance2 = (nx - bx) ** 2 + (ny - by) ** 2
                light -= depth * math.exp(-distance2 / (2 * radius * radius))
            values.append(light)
    peak = max(values)
    small = Image.frombytes("L", (grid_w, grid_h), bytes(_clamp(255 * v / peak) for v in values))
    field = small.resize((width, height), Image.Resampling.BICUBIC)
    channels = [field.point([_clamp(v * gain * exposure) for v in range(256)]) for gain in gains]
    return ImageChops.multiply(scene, Image.merge("RGB", channels))


# --------------------------------------------------------------------------- noise


def _add_noise(
    image: Image.Image,
    rng: random.Random,
    sigma: float,
    grain_radius: float,
    *,
    chroma_sigma: float,
) -> Image.Image:
    luminance = _noise_field(rng, image.size, sigma, grain_radius)
    image = ImageChops.add(
        image, Image.merge("RGB", (luminance, luminance, luminance)), offset=-128
    )
    if chroma_sigma > 0:
        # Colour noise is blotchy in phone photos: build it at half size and stretch it.
        half = (max(1, image.width // 2), max(1, image.height // 2))
        channels = [
            _noise_field(rng, half, chroma_sigma, 0.8).resize(image.size, Image.Resampling.BILINEAR)
            for _ in range(3)
        ]
        image = ImageChops.add(image, Image.merge("RGB", channels), offset=-128)
    return image


def _noise_field(
    rng: random.Random, size: tuple[int, int], sigma: float, grain_radius: float
) -> Image.Image:
    """Seeded noise as an "L" image centred on 128 with standard deviation `sigma`."""
    width, height = size
    noise = Image.frombytes("L", size, rng.randbytes(width * height))
    if grain_radius > 0:
        noise = noise.filter(ImageFilter.GaussianBlur(grain_radius))
    stat = ImageStat.Stat(noise)
    mean, spread = stat.mean[0], max(stat.stddev[0], 1e-6)
    return noise.point([_clamp(128 + (v - mean) * sigma / spread) for v in range(256)])


def _upscaled_noise(
    rng: random.Random, grid: tuple[int, int], size: tuple[int, int], amplitude: float
) -> Image.Image:
    """Smooth low-frequency noise: a small random grid stretched to `size`, around 128."""
    small = Image.frombytes("L", grid, rng.randbytes(grid[0] * grid[1]))
    scale = amplitude / 128
    small = small.point([_clamp(128 + (v - 128) * scale) for v in range(256)])
    return small.resize(size, Image.Resampling.BICUBIC)


# ------------------------------------------------------------------------- helpers


def _uniform(rng: random.Random, bounds: Range) -> float:
    return rng.uniform(bounds[0], bounds[1])


def _clamp(value: float) -> int:
    return max(0, min(255, round(value)))
