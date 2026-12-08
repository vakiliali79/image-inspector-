"""Render the synthetic Phase 3 OCR benchmark set (deterministic).

Usage::

    python -m tools.ocr_bench.generate OUT_DIR [--fonts DIR]

Writes PNG/JPEG images and ``manifest.json`` (ground truth lines in reading order, set,
script, font, degradation and SHA-256 of each file). Fonts are OFL-licensed files from
the Debian/Ubuntu packages ``fonts-vazirmatn``, ``fonts-noto-core`` and
``fonts-dejavu-core``; their SHA-256 values are written into the manifest. Pillow must
have Raqm (complex text layout) so that Persian is shaped and bidi-ordered correctly.
"""

import argparse
import hashlib
import io
import json
import random
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, features

from tools.ocr_bench.corpus import ENGLISH, MIXED, MIXED_LTR, ORDER_SUITE, PERSIAN

FONT_FILES = {
    "vazirmatn": "truetype/vazirmatn/Vazirmatn-Regular.ttf",
    "naskh": "truetype/noto/NotoNaskhArabic-Regular.ttf",
    "noto_sans_arabic": "truetype/noto/NotoSansArabic-Regular.ttf",
    "dejavu": "truetype/dejavu/DejaVuSans.ttf",
    "noto_serif": "truetype/noto/NotoSerif-Regular.ttf",
    "noto_sans": "truetype/noto/NotoSans-Regular.ttf",
}
PERSIAN_FONTS = ("vazirmatn", "naskh", "noto_sans_arabic")
ENGLISH_FONTS = ("dejavu", "noto_serif", "noto_sans")
MIXED_FONTS = ("vazirmatn",)  # has both Arabic-script and Latin glyphs
DEGRADATIONS = ("blur", "small", "jpeg", "noise", "rotate", "low_contrast")
FONT_SIZE = 34  # x-height well above the >= 24 px text height of the clean target
LINES_PER_PAGE = 4


@dataclass(frozen=True)
class Page:
    name: str
    lines: list[str]
    script: str  # persian | english | mixed
    rtl: bool
    font: str


def _font(fonts: Path, key: str, size: int = FONT_SIZE) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(
        str(fonts / FONT_FILES[key]), size, layout_engine=ImageFont.Layout.RAQM
    )


def render(
    lines: list[str], *, rtl: bool, font: ImageFont.FreeTypeFont, width: int = 1100
) -> Image.Image:
    direction = "rtl" if rtl else "ltr"
    language = "fa" if rtl else "en"
    gap = int(font.size * 0.9)
    height = 60 + len(lines) * (font.size + gap)
    image = Image.new("L", (width, height), 255)
    draw = ImageDraw.Draw(image)
    y = 40
    for line in lines:
        box = draw.textbbox((0, 0), line, font=font, direction=direction, language=language)
        text_w = box[2] - box[0]
        x = width - 50 - text_w - box[0] if rtl else 50 - box[0]
        draw.text((x, y), line, font=font, fill=0, direction=direction, language=language)
        y += font.size + gap
    return image


def degrade(image: Image.Image, kind: str, rng: random.Random) -> tuple[Image.Image, str]:
    if kind == "blur":
        return image.filter(ImageFilter.GaussianBlur(1.6)), "png"
    if kind == "small":  # text height drops to about 14 px
        w, h = image.size
        return image.resize((int(w * 0.45), int(h * 0.45)), Image.Resampling.BILINEAR), "png"
    if kind == "jpeg":
        buf = io.BytesIO()
        image.save(buf, "JPEG", quality=12)
        return Image.open(io.BytesIO(buf.getvalue())).convert("L"), "jpg"
    if kind == "noise":  # Gaussian noise, sigma 40, centred on 0
        noise = Image.effect_noise(image.size, 40)
        return ImageChops.add(image, noise, scale=1.0, offset=-128), "png"
    if kind == "rotate":
        angle = rng.choice((-3.0, -2.0, 2.0, 3.0))
        return image.rotate(
            angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=255
        ), "png"
    if kind == "low_contrast":
        return ImageEnhance.Contrast(image).enhance(0.25).point(lambda v: v + 40), "png"
    raise ValueError(kind)


def pages() -> list[Page]:
    out: list[Page] = []

    def chunk(name: str, lines: list[str], script: str, rtl: bool, fonts: tuple[str, ...]) -> None:
        for i in range(0, len(lines), LINES_PER_PAGE):
            out.append(
                Page(
                    f"{name}_{i // LINES_PER_PAGE:02d}",
                    lines[i : i + LINES_PER_PAGE],
                    script,
                    rtl,
                    fonts[(i // LINES_PER_PAGE) % len(fonts)],
                )
            )

    chunk("fa", PERSIAN, "persian", True, PERSIAN_FONTS)
    chunk("en", ENGLISH, "english", False, ENGLISH_FONTS)
    chunk("mx", MIXED, "mixed", True, MIXED_FONTS)
    chunk("mxl", MIXED_LTR, "mixed", False, MIXED_FONTS)
    return out


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--fonts", type=Path, default=Path("/usr/share/fonts"))
    args = parser.parse_args()
    if not features.check("raqm"):
        raise SystemExit("Pillow without Raqm cannot shape Persian text")
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(20261208)
    random.seed(
        20261208
    )  # Image.effect_noise uses the C library RNG; results are still recorded by hash
    items = []
    for index, page in enumerate(pages()):
        font = _font(args.fonts, page.font)
        clean = render(page.lines, rtl=page.rtl, font=font)
        path = out / f"clean_{page.name}.png"
        clean.save(path)
        items.append(
            {
                "file": path.name,
                "set": "clean",
                "script": page.script,
                "rtl": page.rtl,
                "font": page.font,
                "degradation": None,
                "lines": page.lines,
                "sha256": _sha(path),
            }
        )
        kind = DEGRADATIONS[index % len(DEGRADATIONS)]
        degraded, ext = degrade(clean, kind, rng)
        path = out / f"degraded_{page.name}.{ext}"
        degraded.save(path, quality=95) if ext == "jpg" else degraded.save(path)
        items.append(
            {
                "file": path.name,
                "set": "degraded",
                "script": page.script,
                "rtl": page.rtl,
                "font": page.font,
                "degradation": kind,
                "lines": page.lines,
                "sha256": _sha(path),
            }
        )
    for key, line in ORDER_SUITE.items():
        has_latin = any("A" <= c <= "Z" or "a" <= c <= "z" for c in line)
        # The Noto Arabic fonts have no Latin glyphs (they would render as boxes).
        for font_key in ("vazirmatn",) if has_latin else ("vazirmatn", "noto_sans_arabic"):
            img = render([line], rtl=True, font=_font(args.fonts, font_key))
            path = out / f"order_{key}_{font_key}.png"
            img.save(path)
            items.append(
                {
                    "file": path.name,
                    "set": "order",
                    "script": "persian",
                    "rtl": True,
                    "font": font_key,
                    "degradation": None,
                    "lines": [line],
                    "sha256": _sha(path),
                }
            )
    fonts = {k: {"file": v, "sha256": _sha(args.fonts / v)} for k, v in FONT_FILES.items()}
    manifest = {
        "version": 1,
        "font_size": FONT_SIZE,
        "fonts": fonts,
        "raqm": features.version("raqm"),
        "items": items,
    }
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(f"{len(items)} images written to {out}")


if __name__ == "__main__":
    main()
