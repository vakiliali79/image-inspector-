"""Synthetic, deterministic images for the Phase 5 classification tests and evaluation.

One generator per category; each takes a seed and varies size, colours, layout and
content. They are **synthetic**: they show that the rules respond to the features each
category is defined by. They say nothing about accuracy on real photographs.

Each sample records the text it drew (``rows``: box and words), so tests can build a
matching OCR result without the engine (:func:`ocr_for`). The evaluation tool runs the
real engine instead.
"""

import math
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from tests.support.quality_images import add_noise

if TYPE_CHECKING:
    from image_inspector.ocr.result import OcrResult

Box = tuple[int, int, int, int]
LABELS = (
    "document",
    "invoice_receipt",
    "screenshot",
    "poster",
    "handwriting",
    "chart_table",
    "photo",
    "unknown",
)
WORDS = (
    *("the", "of", "and", "report", "section", "page", "number", "date", "name"),
    *("office", "year", "city", "road", "north", "summary", "review", "member"),
    *("project", "meeting", "notes", "plan", "team", "results", "data", "level"),
)


@dataclass
class Sample:
    image: Image.Image
    label: str
    rows: list[tuple[Box, list[str]]] = field(default_factory=list)
    ink_regions: list[Box] = field(default_factory=list)  # ink OCR cannot read


def _font(size: int, path: str | None = None) -> ImageFont.FreeTypeFont:
    if path is not None:
        return ImageFont.truetype(path, size)
    font = ImageFont.load_default(size=size)
    assert isinstance(font, ImageFont.FreeTypeFont)  # Pillow ships a scalable default font
    return font


def _text(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    words: list[str],
    font: ImageFont.FreeTypeFont,
    fill: tuple[int, int, int],
    rows: list[tuple[Box, list[str]]],
    anchor: str = "la",
) -> Box:
    text = " ".join(words)
    draw.text(xy, text, fill=fill, font=font, anchor=anchor)
    left, top, right, bottom = (int(v) for v in draw.textbbox(xy, text, font=font, anchor=anchor))
    rows.append(((left, top, right, bottom), words))
    return (left, top, right, bottom)


def _words(rng: random.Random, n: int) -> list[str]:
    return [rng.choice(WORDS) for _ in range(n)]


def _paper(rng: random.Random, size: tuple[int, int]) -> Image.Image:
    tone = rng.randint(220, 245)
    return Image.new("RGB", size, (tone, tone, tone - rng.randint(0, 8)))


# ------------------------------------------------------------------ generators


def document(seed: int, keywords: tuple[str, ...] = ("CERTIFICATE", "ISSUED")) -> Sample:
    rng = random.Random(seed)
    w = rng.choice([900, 1100, 1240])
    h = round(w * rng.uniform(1.3, 1.45))
    image = _paper(rng, (w, h))
    draw = ImageDraw.Draw(image)
    rows: list[tuple[Box, list[str]]] = []
    if rng.random() < 0.5:  # certificate frame
        m = round(w * 0.04)
        draw.rectangle((m, m, w - m, h - m), outline=(60, 60, 90), width=4)
    size = rng.randint(22, 30)
    title = _font(round(size * 1.5))
    _text(draw, (w // 2, round(h * 0.1)), [keywords[0]], title, (20, 20, 40), rows, "ma")
    body = _font(size)
    y = round(h * 0.2)
    i = 0
    while y < h * 0.85:
        n = rng.randint(5, 9)
        words = _words(rng, n)
        if i == 2:
            words[1] = keywords[1]
        _text(draw, (round(w * 0.1), y), words, body, (25, 25, 25), rows)
        y += round(size * rng.uniform(1.7, 2.0))
        i += 1
    return Sample(add_noise(image, 3, seed), "document", rows)


def invoice(seed: int, narrow: bool | None = None) -> Sample:
    rng = random.Random(seed)
    narrow = rng.random() < 0.5 if narrow is None else narrow
    w = rng.choice([420, 480, 560]) if narrow else rng.choice([900, 1100])
    h = round(w * (rng.uniform(2.2, 3.0) if narrow else rng.uniform(1.3, 1.45)))
    image = _paper(rng, (w, h))
    draw = ImageDraw.Draw(image)
    rows: list[tuple[Box, list[str]]] = []
    size = rng.randint(18, 24) if narrow else rng.randint(22, 28)
    font = _font(size)
    title = rng.choice(["INVOICE", "RECEIPT"])
    _text(draw, (w // 2, round(size * 1.5)), [title], _font(round(size * 1.4)), (10, 10, 10),
          rows, "ma")  # fmt: skip
    y = round(size * 4)
    items = ["coffee", "bread", "milk", "rice", "tea", "sugar", "oil", "eggs", "cheese"]
    for _ in range(rng.randint(5, 9)):
        _text(draw, (round(w * 0.06), y), [rng.choice(items), "x", str(rng.randint(1, 5))],
              font, (20, 20, 20), rows)  # fmt: skip
        amount = f"{rng.randint(10, 999)},{rng.randint(100, 999)}"
        _text(draw, (round(w * 0.94), y), [amount], font, (20, 20, 20), rows, "ra")
        y += round(size * 1.6)
    for label in ("SUBTOTAL", "TAX", "TOTAL"):
        _text(draw, (round(w * 0.06), y), [label], font, (10, 10, 10), rows)
        _text(draw, (round(w * 0.94), y), [f"{rng.randint(100, 9999)},000"], font,
              (10, 10, 10), rows, "ra")  # fmt: skip
        y += round(size * 1.6)
    return Sample(add_noise(image, 3, seed), "invoice_receipt", rows)


def screenshot(seed: int) -> Sample:
    rng = random.Random(seed)
    phone = rng.random() < 0.6
    size_px = (
        rng.choice([(720, 1520), (1080, 2340), (1170, 2532)])
        if phone
        else rng.choice([(1366, 768), (1920, 1080), (1280, 720)])
    )
    w, h = size_px
    bg = rng.choice([(255, 255, 255), (245, 246, 250), (30, 32, 38)])
    accent = rng.choice([(33, 150, 243), (76, 175, 80), (233, 30, 99), (0, 136, 204)])
    fg = (20, 20, 20) if sum(bg) > 400 else (235, 235, 235)
    image = Image.new("RGB", size_px, bg)
    draw = ImageDraw.Draw(image)
    rows: list[tuple[Box, list[str]]] = []
    bar = round(h * 0.035)
    draw.rectangle((0, 0, w, bar), fill=(0, 0, 0) if phone else (60, 60, 60))
    _text(draw, (round(w * 0.04), bar // 4), ["12:45"], _font(max(12, bar // 2)), (255, 255, 255),
          rows)  # fmt: skip
    head = round(h * 0.08)
    draw.rectangle((0, bar, w, bar + head), fill=accent)
    font = _font(max(14, round(min(w, h) * 0.03)))
    _text(draw, (round(w * 0.05), bar + head // 3), _words(rng, 2), font, (255, 255, 255), rows)
    y = bar + head + round(h * 0.02)
    while y < h * 0.85:
        mine = rng.random() < 0.5
        bw = round(w * rng.uniform(0.35, 0.7))
        bh = round(font.size * 2.6)
        x0 = w - bw - round(w * 0.04) if mine else round(w * 0.04)
        fill = accent if mine else ((230, 230, 235) if sum(bg) > 400 else (55, 58, 66))
        draw.rounded_rectangle((x0, y, x0 + bw, y + bh), radius=round(bh * 0.3), fill=fill)
        colour = (255, 255, 255) if mine else fg
        _text(draw, (x0 + round(bh * 0.4), y + round(bh * 0.3)), _words(rng, rng.randint(2, 5)),
              font, colour, rows)  # fmt: skip
        y += bh + round(h * 0.02)
    draw.rectangle(
        (0, round(h * 0.92), w, h), fill=(240, 240, 240) if sum(bg) > 400 else (45, 47, 53)
    )
    return Sample(image, "screenshot", rows)


def poster(seed: int) -> Sample:
    rng = random.Random(seed)
    w = rng.choice([800, 1000, 1200])
    h = round(w * rng.uniform(1.2, 1.5))
    c1 = (rng.randint(120, 255), rng.randint(0, 120), rng.randint(0, 200))
    c2 = (rng.randint(0, 120), rng.randint(60, 200), rng.randint(120, 255))
    image = Image.new("RGB", (w, h))
    draw = ImageDraw.Draw(image)
    for y in range(h):
        k = y / h
        draw.line(
            (0, y, w, y), fill=tuple(round(a + (b - a) * k) for a, b in zip(c1, c2, strict=True))
        )
    for _ in range(rng.randint(3, 7)):
        r = rng.randint(40, 200)
        x, y = rng.randrange(w), rng.randrange(h)
        blob = (rng.randint(200, 255), rng.randint(150, 255), rng.randint(0, 80))
        draw.ellipse((x - r, y - r, x + r, y + r), fill=blob)
    rows: list[tuple[Box, list[str]]] = []
    big = _font(round(w * rng.uniform(0.09, 0.13)))
    _text(draw, (w // 2, round(h * 0.12)), [rng.choice(["SALE", "MEGA", "OFFER", "NEW"])], big,
          (255, 255, 255), rows, "ma")  # fmt: skip
    _text(draw, (w // 2, round(h * 0.3)), [f"{rng.choice([30, 40, 50, 70])}%", "OFF"],
          _font(round(w * 0.08)), (255, 240, 0), rows, "ma")  # fmt: skip
    small = _font(round(w * 0.035))
    for i in range(rng.randint(1, 3)):
        _text(draw, (w // 2, round(h * (0.75 + 0.06 * i))), _words(rng, 3), small,
              (255, 255, 255), rows, "ma")  # fmt: skip
    return Sample(add_noise(image, 2, seed), "poster", rows)


def handwriting(seed: int) -> Sample:
    rng = random.Random(seed)
    w = rng.choice([900, 1100])
    h = round(w * rng.uniform(1.25, 1.4))
    image = _paper(rng, (w, h))
    draw = ImageDraw.Draw(image)
    if rng.random() < 0.5:  # ruled notebook lines
        for y in range(round(h * 0.1), h, round(h * 0.045)):
            draw.line((0, y, w, y), fill=(170, 190, 220), width=1)
    ink = rng.choice([(20, 30, 120), (25, 25, 25), (10, 40, 90)])
    regions: list[Box] = []
    gap = round(h * rng.uniform(0.045, 0.06))
    y = round(h * 0.1)
    width_px = rng.randint(2, 4)
    while y < h * 0.85:
        x = round(w * 0.08) + rng.randint(0, 20)
        line_end = round(w * rng.uniform(0.6, 0.92))
        top = y
        while x < line_end:
            word = rng.randint(40, 140)
            pts = []
            amp = gap * rng.uniform(0.18, 0.3)
            freq = rng.uniform(0.15, 0.3)
            slant = rng.uniform(-0.3, 0.3)
            for t in range(0, word, 3):
                yy = y + amp * math.sin(t * freq + rng.random() * 0.5) + rng.uniform(-2, 2)
                pts.append((x + t + slant * (yy - y), yy))
            draw.line(pts, fill=ink, width=width_px, joint="curve")
            x += word + rng.randint(15, 35)
        regions.append((round(w * 0.06), max(0, top - gap // 2), min(w, x), min(h, top + gap // 2)))
        y += gap + rng.randint(-4, 4)
    image = image.filter(ImageFilter.GaussianBlur(0.6))
    return Sample(add_noise(image, 3, seed), "handwriting", [], regions)


def chart_table(seed: int) -> Sample:
    rng = random.Random(seed)
    return _table(rng, seed) if rng.random() < 0.5 else _chart(rng, seed)


def _table(rng: random.Random, seed: int) -> Sample:
    w = rng.choice([1000, 1200, 1400])
    h = round(w * rng.uniform(0.6, 0.9))
    image = Image.new("RGB", (w, h), (250, 250, 250))
    draw = ImageDraw.Draw(image)
    rows: list[tuple[Box, list[str]]] = []
    cols, nrows = rng.randint(3, 6), rng.randint(5, 10)
    x0, y0, x1, y1 = round(w * 0.05), round(h * 0.08), round(w * 0.95), round(h * 0.92)
    cw, rh = (x1 - x0) / cols, (y1 - y0) / nrows
    draw.rectangle((x0, y0, x1, y0 + rh), fill=rng.choice([(220, 230, 245), (235, 235, 235)]))
    for i in range(nrows + 1):
        draw.line((x0, round(y0 + i * rh), x1, round(y0 + i * rh)), fill=(60, 60, 60), width=2)
    for j in range(cols + 1):
        draw.line((round(x0 + j * cw), y0, round(x0 + j * cw), y1), fill=(60, 60, 60), width=2)
    font = _font(max(14, round(rh * 0.4)))
    for i in range(nrows):
        for j in range(cols):
            cell = rng.choice(WORDS) if i == 0 or j == 0 else str(rng.randint(100, 99999))
            _text(draw, (round(x0 + j * cw + 8), round(y0 + i * rh + rh * 0.3)), [cell], font,
                  (20, 20, 20), rows)  # fmt: skip
    return Sample(add_noise(image, 2, seed), "chart_table", rows)


def _chart(rng: random.Random, seed: int) -> Sample:
    w = rng.choice([1000, 1200])
    h = round(w * rng.uniform(0.6, 0.75))
    image = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(image)
    rows: list[tuple[Box, list[str]]] = []
    ox, oy = round(w * 0.1), round(h * 0.85)
    top, right = round(h * 0.1), round(w * 0.95)
    draw.line((ox, top, ox, oy), fill=(30, 30, 30), width=3)
    draw.line((ox, oy, right, oy), fill=(30, 30, 30), width=3)
    n = rng.randint(4, 9)
    step = (right - ox) / n
    colour = rng.choice([(66, 133, 244), (219, 68, 55), (15, 157, 88), (244, 180, 0)])
    if rng.random() < 0.6:
        for i in range(n):
            bh = rng.uniform(0.15, 0.95) * (oy - top)
            left, right_x = (
                round(ox + i * step + step * 0.2),
                round(ox + (i + 1) * step - step * 0.2),
            )
            draw.rectangle((left, round(oy - bh), right_x, oy - 2), fill=colour)
    else:
        pts = [
            (ox + i * step + step / 2, oy - rng.uniform(0.15, 0.95) * (oy - top)) for i in range(n)
        ]
        draw.line(pts, fill=colour, width=4)
    font = _font(max(14, round(h * 0.03)))
    for i in range(n):
        _text(draw, (round(ox + i * step + step / 2), oy + 10), [str(2015 + i)], font,
              (40, 40, 40), rows, "ma")  # fmt: skip
    _text(draw, (w // 2, round(h * 0.02)), _words(rng, 3), _font(max(16, round(h * 0.04))),
          (20, 20, 20), rows, "ma")  # fmt: skip
    return Sample(add_noise(image, 2, seed), "chart_table", rows)


def photo(seed: int) -> Sample:
    """A natural-looking scene: smooth sky/ground gradients, soft blobs, strong noise."""
    rng = random.Random(seed)
    w, h = rng.choice([(1200, 900), (1600, 1200), (900, 1200)])
    image = Image.new("RGB", (w, h))
    draw = ImageDraw.Draw(image)
    horizon = round(h * rng.uniform(0.35, 0.65))
    sky = (rng.randint(80, 160), rng.randint(130, 200), rng.randint(190, 250))
    ground = (rng.randint(60, 140), rng.randint(80, 150), rng.randint(30, 90))
    for y in range(h):
        if y < horizon:
            k = y / horizon
            c = tuple(round(v * (1 - 0.3 * k) + 255 * 0.3 * k) for v in sky)
        else:
            k = (y - horizon) / max(1, h - horizon)
            c = tuple(round(v * (1 - 0.4 * k)) for v in ground)
        draw.line((0, y, w, y), fill=c)
    for _ in range(rng.randint(8, 20)):
        r = rng.randint(20, 160)
        x, y = rng.randrange(w), rng.randrange(horizon // 2, h)
        c = (rng.randint(30, 200), rng.randint(60, 200), rng.randint(20, 160))
        draw.ellipse((x - r, y - r * 0.7, x + r, y + r * 0.7), fill=c)
    image = image.filter(ImageFilter.GaussianBlur(rng.uniform(2, 5)))
    return Sample(add_noise(image, rng.uniform(5, 9), seed), "photo")


def other(seed: int) -> Sample:
    """Images that belong to no category: blank frames, noise, geometric patterns."""
    rng = random.Random(seed)
    kind = seed % 3
    if kind == 0:
        tone = rng.randint(20, 240)
        image = add_noise(Image.new("RGB", (900, 900), (tone, tone, tone)), 2, seed)
    elif kind == 1:
        image = Image.effect_noise((800, 800), rng.uniform(30, 60)).convert("RGB")
    else:
        image = Image.new("RGB", (900, 900), (255, 255, 255))
        draw = ImageDraw.Draw(image)
        cell = rng.randint(40, 120)
        for y in range(0, 900, cell):
            for x in range(0, 900, cell):
                if (x // cell + y // cell) % 2:
                    draw.rectangle((x, y, x + cell, y + cell), fill=(0, 0, 0))
    return Sample(image, "unknown")


GENERATORS: dict[str, Callable[[int], Sample]] = {
    "document": document,
    "invoice_receipt": invoice,
    "screenshot": screenshot,
    "poster": poster,
    "handwriting": handwriting,
    "chart_table": chart_table,
    "photo": photo,
    "unknown": other,
}


# ------------------------------------------------------------------ matching OCR results


def ocr_for(sample: Sample, *, confidence: float = 0.93) -> "OcrResult":
    """An OCR result with the drawn words in their boxes (no engine involved). Ink that
    is not text (handwriting) becomes ``not_recognised`` regions, as the engine reports."""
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
    for (x0, y0, x1, y1), words in sample.rows:
        step = (x1 - x0) / max(1, len(words))
        engine_words = tuple(
            EngineWord(word, confidence, (round(x0 + i * step), y0, round(x0 + (i + 1) * step), y1))
            for i, word in enumerate(words)
        )
        lines.append(EngineLine(engine_words))
    w, h = sample.image.size
    meta = ResultMeta(
        engine_version="5.3.4", languages="fas+eng|fas", image_width=w, image_height=h,
        orientation_degrees=0, orientation_source="osd", scale=1.0, duration_ms=1,
        skew_degrees=0.0, layout="lines",
    )  # fmt: skip
    blocks = [EngineBlock(tuple(lines))] if lines else []
    return build_result(
        blocks, meta, lambda b: b, Tiers(), NormalizationConfig(),
        not_recognised=sample.ink_regions,
    )  # fmt: skip
