"""Synthetic, deterministic images for the Phase 4 quality tests and benchmark.

Every image is generated from parameters, so the "true" defect is known exactly. These are
**synthetic** results: they show that each check responds to the defect it targets and
stays quiet on clean input. They say nothing about accuracy on real phone photographs.

A "document" is a light page with rows of dark text (Pillow's bundled font), optionally
lying on a darker table so the page edges are visible, as in a typical phone photo.
"""

import random
from dataclasses import dataclass
from typing import TYPE_CHECKING

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

if TYPE_CHECKING:
    from image_inspector.ocr.result import OcrResult

WORDS = [
    "INVOICE",
    "2024",
    "TOTAL",
    "1350000",
    "RIAL",
    "DATE",
    "1403/05/12",
    "ACCOUNT",
    "6037",
    "9975",
    "1234",
    "5678",
    "TRANSFER",
    "RECEIPT",
    "REFERENCE",
    "88412",
    "AMOUNT",
    "BALANCE",
    "BRANCH",
    "TEHRAN",
    "PAYMENT",
    "CARD",
]


@dataclass(frozen=True, slots=True)
class Doc:
    image: Image.Image
    page_box: tuple[int, int, int, int]  # page in image coordinates
    line_boxes: tuple[tuple[int, int, int, int], ...]  # text rows in image coordinates


def _text_rows(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    size: int,
    ink: int,
    rng: random.Random,
) -> list[tuple[int, int, int, int]]:
    font = ImageFont.load_default(size=size)
    x0, y0, x1, y1 = box
    rows = []
    y = y0
    step = round(size * 1.8)
    while y + size <= y1:
        words: list[str] = []
        while True:
            candidate = " ".join([*words, rng.choice(WORDS)])
            if draw.textlength(candidate, font=font) > (x1 - x0) * rng.uniform(0.7, 1.0):
                break
            words.append(candidate.split(" ")[-1])
        if words:
            text = " ".join(words)
            draw.text((x0, y), text, fill=(ink, ink, ink), font=font)
            left, top, right, bottom = draw.textbbox((x0, y), text, font=font)
            rows.append((int(left), int(top), int(right), int(bottom)))
        y += step
    return rows


def document(
    size: tuple[int, int] = (1200, 1600),
    *,
    text_size: int = 28,
    page: int = 238,
    ink: int = 30,
    table: int | None = 90,
    margin: float = 0.08,
    seed: int = 1,
) -> Doc:
    """A text page. With ``table`` the page is inset by ``margin`` on a darker table."""
    rng = random.Random(seed)
    w, h = size
    background = table if table is not None else page
    image = Image.new("RGB", size, (background, background, round(background * 0.9)))
    draw = ImageDraw.Draw(image)
    if table is not None:
        mx, my = round(w * margin), round(h * margin)
        page_box = (mx, my, w - mx, h - my)
        draw.rectangle((page_box[0], page_box[1], page_box[2] - 1, page_box[3] - 1),
                       fill=(page, page, page))  # fmt: skip
    else:
        page_box = (0, 0, w, h)
    pw, ph = page_box[2] - page_box[0], page_box[3] - page_box[1]
    text_box = (
        page_box[0] + round(pw * 0.08),
        page_box[1] + round(ph * 0.06),
        page_box[2] - round(pw * 0.08),
        page_box[3] - round(ph * 0.06),
    )
    rows = _text_rows(draw, text_box, text_size, ink, rng)
    return Doc(add_noise(image, 3, seed), page_box, tuple(rows))


def add_noise(image: Image.Image, sigma: float, seed: int = 1) -> Image.Image:
    """Mild sensor-like noise (deterministic), so no image is unnaturally flat."""
    if sigma <= 0:
        return image
    rng = random.Random(seed)
    w, h = image.size
    tile = Image.new("L", (64, 64))
    tile.putdata([max(0, min(255, round(128 + rng.gauss(0, sigma)))) for _ in range(64 * 64)])
    noise = Image.new("L", (w, h))
    for y in range(0, h, 64):
        for x in range(0, w, 64):
            noise.paste(tile, (x, y))
    noise_rgb = Image.merge("RGB", (noise, noise, noise))
    return ImageChops.add(image, noise_rgb, scale=1.0, offset=-128)


# ------------------------------------------------------------------ degradations


def blur(image: Image.Image, radius: float) -> Image.Image:
    return image.filter(ImageFilter.GaussianBlur(radius))


def exposure(image: Image.Image, gain: float, offset: float = 0.0) -> Image.Image:
    """Multiply by ``gain`` and add ``offset`` (clipped), like a wrong exposure."""
    return image.point(lambda v: max(0, min(255, round(v * gain + offset))))


def contrast(image: Image.Image, factor: float, centre: float = 128.0) -> Image.Image:
    """Compress the tonal range around ``centre`` by ``factor`` (< 1 lowers contrast)."""
    return image.point(lambda v: max(0, min(255, round(centre + (v - centre) * factor))))


def downscale(image: Image.Image, short_side: int) -> Image.Image:
    w, h = image.size
    factor = short_side / min(w, h)
    size = (max(1, round(w * factor)), max(1, round(h * factor)))
    return image.resize(size, Image.Resampling.LANCZOS)


def rotate_quarter(image: Image.Image, degrees: int) -> Image.Image:
    """Counter-clockwise quarter turn, as a phone held sideways would produce."""
    transpose = {
        90: Image.Transpose.ROTATE_90,
        180: Image.Transpose.ROTATE_180,
        270: Image.Transpose.ROTATE_270,
    }
    return image.transpose(transpose[degrees]) if degrees else image.copy()


def skew(image: Image.Image, degrees: float, fill: int = 90) -> Image.Image:
    """Tilt the content counter-clockwise by ``degrees``; keeps the size."""
    return image.rotate(
        degrees, resample=Image.Resampling.BICUBIC, fillcolor=(fill, fill, round(fill * 0.9))
    )


def glare(
    image: Image.Image,
    centre: tuple[float, float] = (0.5, 0.4),
    radius: float = 0.12,
    strength: float = 1.0,
) -> Image.Image:
    """A soft specular highlight: saturates to white in the middle, fades out."""
    w, h = image.size
    r = radius * min(w, h)
    cx, cy = centre[0] * w, centre[1] * h
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).ellipse(
        (cx - r, cy - r * 0.7, cx + r, cy + r * 0.7), fill=round(255 * strength)
    )
    mask = mask.filter(ImageFilter.GaussianBlur(r * 0.25))
    white = Image.new("RGB", (w, h), (255, 255, 255))
    lifted = Image.composite(white, image, mask)
    core = mask.point(lambda v: 255 if v >= 200 else 0)
    return Image.composite(white, lifted, core)


def crop_side(image: Image.Image, side: str, fraction: float) -> Image.Image:
    """Remove ``fraction`` of the image from one side."""
    w, h = image.size
    cut_w, cut_h = round(w * fraction), round(h * fraction)
    box = {
        "left": (cut_w, 0, w, h),
        "right": (0, 0, w - cut_w, h),
        "top": (0, cut_h, w, h),
        "bottom": (0, 0, w, h - cut_h),
    }[side]
    return image.crop(box)


# ------------------------------------------------------------------ non-documents


def blank(size: tuple[int, int] = (1000, 800), level: int = 230, seed: int = 2) -> Image.Image:
    return add_noise(Image.new("RGB", size, (level, level, level)), 1.5, seed)


def photo(size: tuple[int, int] = (1200, 900), seed: int = 3) -> Image.Image:
    """A colourful non-document scene: gradient sky, shapes, sharp edges."""
    rng = random.Random(seed)
    w, h = size
    image = Image.new("RGB", size)
    draw = ImageDraw.Draw(image)
    for y in range(h):
        k = y / h
        sky = (round(70 + 120 * k), round(120 + 60 * k), round(200 - 80 * k))
        draw.line((0, y, w, y), fill=sky)
    for _ in range(25):
        x, y = rng.randrange(w), rng.randrange(h)
        r = rng.randrange(20, 160)
        colour = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        if rng.random() < 0.5:
            draw.ellipse((x - r, y - r, x + r, y + r), fill=colour)
        else:
            draw.rectangle((x - r, y - r // 2, x + r, y + r // 2), fill=colour)
    return add_noise(image, 4, seed)


# ------------------------------------------------------------------ matching OCR results

Box = tuple[int, int, int, int]


def crop_rows(
    rows: tuple[Box, ...], size: tuple[int, int], side: str, fraction: float
) -> list[Box]:
    """Text rows after :func:`crop_side`: shifted and clipped; rows cut away are dropped."""
    w, h = size
    cut_w, cut_h = round(w * fraction), round(h * fraction)
    dx, dy = (cut_w if side == "left" else 0), (cut_h if side == "top" else 0)
    new_w = w - cut_w if side in ("left", "right") else w
    new_h = h - cut_h if side in ("top", "bottom") else h
    out = []
    for x0, y0, x1, y1 in rows:
        box = (max(0, x0 - dx), max(0, y0 - dy), min(new_w, x1 - dx), min(new_h, y1 - dy))
        if box[2] - box[0] >= 4 and box[3] - box[1] >= 4:
            out.append(box)
    return out


def ocr_for(
    size: tuple[int, int],
    rows: "list[Box] | tuple[Box, ...]",
    *,
    confidence: float = 0.95,
    orientation: int = 0,
    source: str = "osd",
    words_per_row: int = 4,
) -> "OcrResult":
    """An OCR result whose words tile the given text rows (no engine involved)."""
    from image_inspector.ocr.layout import (
        EngineBlock,
        EngineLine,
        EngineWord,
        ResultMeta,
        Tiers,
        build_result,
    )
    from image_inspector.ocr.normalize import NormalizationConfig

    lines = []
    for x0, y0, x1, y1 in rows:
        step = (x1 - x0) / words_per_row
        words = []
        for j in range(words_per_row):
            a, b = round(x0 + j * step), round(x0 + (j + 1) * step - min(8, step / 4))
            if j == words_per_row - 1:
                b = x1  # the last word ends where the row ends
            if b - a >= 2:
                words.append(EngineWord("TOTAL", confidence, (a, y0, b, y1)))
        if words:
            lines.append(EngineLine(tuple(words)))
    meta = ResultMeta(
        engine_version="5.3.4", languages="fas+eng|fas", image_width=size[0],
        image_height=size[1], orientation_degrees=orientation, orientation_source=source,
        scale=1.0, duration_ms=1, skew_degrees=0.0, layout="lines",
    )  # fmt: skip
    blocks = [EngineBlock(tuple(lines))] if lines else []
    return build_result(blocks, meta, lambda b: b, Tiers(), NormalizationConfig())
