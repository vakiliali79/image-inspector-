"""Investigation probe (2026-12-09 real-receipt failure): how image size and simple
preprocessing affect local OCR, quality, classification and the Phase 6 scores on a
**synthetic** printed Persian bank-transfer receipt.

The receipt is entirely fictional (bank name, people, numbers); no real document is
used. The real pipeline code runs unchanged: Tesseract (``TesseractOcr``), the Phase 4
quality analysis, the Phase 5 classifier and the Phase 6 scores. Nothing is written
except the JSON summary on stdout.

    II_TEST_TESSERACT_LIB=... II_TEST_TESSDATA_DIR=... \\
        uv run --frozen python -m tools.receipt_probe.run --fonts /usr/share/fonts

Character accuracy is ``difflib.SequenceMatcher.ratio`` between the reference text and
the OCR ``text_norm`` (both whitespace-collapsed), a rough similarity, not a CER
standard. Unreadable lines count as missing text.
"""

import argparse
import difflib
import io
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from image_inspector.classify import classify
from image_inspector.ocr.engine import OcrConfig, TesseractOcr
from image_inspector.quality import analyse
from image_inspector.report.digits import normalize_digits
from image_inspector.report.scores import quality_score, readability_score

FULL = (1194, 1536)  # the size seen in the test conversation
SMALL = (394, 507)  # the size the bot reported
# Fictional receipt. Persian digits as printed by many bank apps.
LINES = [
    ("بانک نمونه", 2.0),
    ("رسید انتقال وجه", 1.4),
    ("وضعیت: موفق", 1.0),
    ("مبلغ: ۲٬۵۰۰٬۰۰۰ ریال", 1.2),
    ("از کارت: ۶۰۳۷-۹۹**-****-۱۲۳۴", 1.0),
    ("به کارت: ۵۰۲۲-۲۹**-****-۵۶۷۸", 1.0),
    ("نام گیرنده: علی آزمایشی", 1.0),
    ("تاریخ: ۱۴۰۳/۰۵/۱۲", 1.0),
    ("ساعت: ۱۴:۳۵:۲۰", 1.0),
    ("شماره پیگیری: ۱۲۳۴۵۶", 1.0),
    ("شماره مرجع: ۹۸۷۶۵۴۳۲۱۰", 1.0),
    ("توضیحات: آزمون", 1.0),
]


def render(fonts: Path, *, background: int = 255) -> Image.Image:
    """The receipt as a phone screenshot-like printed page at FULL size."""
    font_path = next(fonts.rglob("Vazirmatn-Regular.ttf"))
    page = Image.new("RGB", FULL, (background,) * 3)
    draw = ImageDraw.Draw(page)
    y = 90
    for text, scale in LINES:
        font = ImageFont.truetype(str(font_path), round(38 * scale))
        draw.text((FULL[0] - 90, y), text, fill=(25, 25, 25), font=font, anchor="ra",
                  direction="rtl", language="fa")  # fmt: skip
        y += round(38 * scale * 2.1)
    return page


def on_table(page: Image.Image) -> Image.Image:
    """The page photographed on a darker surface (receipt smaller than the frame)."""
    frame = Image.new("RGB", FULL, (110, 100, 90))
    inner = page.resize((round(FULL[0] * 0.86), round(FULL[1] * 0.86)), Image.Resampling.LANCZOS)
    frame.paste(inner, ((FULL[0] - inner.width) // 2, (FULL[1] - inner.height) // 2))
    return frame


def jpeg(image: Image.Image, quality: int = 85) -> Image.Image:
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=quality)
    buf.seek(0)
    return Image.open(buf).convert("RGB")


def variants(fonts: Path) -> dict[str, Image.Image]:
    page = render(fonts)
    small = jpeg(page.resize(SMALL, Image.Resampling.LANCZOS))
    blur_full = jpeg(page.filter(ImageFilter.GaussianBlur(2.0)))
    blur_small = jpeg(
        page.filter(ImageFilter.GaussianBlur(2.0)).resize(SMALL, Image.Resampling.LANCZOS)
    )
    photo = on_table(page)
    return {
        "full_1194x1536": jpeg(page),
        "small_394x507": small,
        "full_blur": blur_full,
        "small_blur": blur_small,
        "photo_on_table_full": jpeg(photo),
        "photo_on_table_small": jpeg(photo.resize(SMALL, Image.Resampling.LANCZOS)),
        # Preprocessing candidates, applied to the small image (the original is kept):
        "small_upscaled_x3": small.resize(FULL, Image.Resampling.LANCZOS),
        "small_gray_autocontrast": ImageOps.autocontrast(
            ImageOps.grayscale(small), cutoff=1
        ).convert("RGB"),
        "small_sharpened": ImageEnhance.Sharpness(small).enhance(2.0),
        "small_blur_sharpened": ImageEnhance.Sharpness(blur_small).enhance(2.0),
    }


def _collapse(text: str) -> str:
    return " ".join(text.split())


def run_case(name: str, image: Image.Image, ocr: TesseractOcr) -> dict[str, Any]:
    started = time.perf_counter()
    result = ocr.recognise(image)
    ocr_ms = (time.perf_counter() - started) * 1000
    quality = analyse(image, result)
    cls = classify(image, result, quality)
    reference = _collapse(normalize_digits("\n".join(t for t, _ in LINES)))
    read = _collapse(" ".join(line.text_norm for line in result.lines if line.tier != "unreadable"))
    similarity = difflib.SequenceMatcher(None, reference, read, autojunk=False).ratio()
    digits_ref = [w for w in reference.split() if any(ch.isdigit() for ch in w)]
    digits_found = sum(1 for w in digits_ref if w in read.split())
    q, r = quality_score(quality), readability_score(result, quality)
    return {
        "case": name,
        "size": list(image.size),
        "ocr": {
            "lines": result.stats.line_count,
            "words": result.stats.word_count,
            "mean_confidence": round(result.stats.mean_confidence, 3),
            "low_or_unreadable_lines": result.stats.low_confidence_lines
            + result.stats.unreadable_lines,
            "unreadable_regions": result.stats.unreadable_regions,
            "similarity_to_reference": round(similarity, 3),
            "numeric_tokens_exact": f"{digits_found}/{len(digits_ref)}",
            "ms": round(ocr_ms),
        },
        "quality_issues": [f"{i.type}:{i.status}:{i.severity}" for i in quality.issues],
        "quality_score": q.value,
        "readability_score": r.value,
        "classification": cls.label,
        "class_scores_top": sorted(
            ((k, round(v, 2)) for k, v in cls.scores.items()), key=lambda kv: -kv[1]
        )[:3],
        "class_reasons": list(cls.reasons),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fonts", type=Path, default=Path("/usr/share/fonts"))
    args = parser.parse_args()
    lib, tessdata = os.environ.get("II_TEST_TESSERACT_LIB"), os.environ.get("II_TEST_TESSDATA_DIR")
    if not lib or not tessdata:
        print("set II_TEST_TESSERACT_LIB and II_TEST_TESSDATA_DIR", file=sys.stderr)
        return 2
    ocr = TesseractOcr(OcrConfig(tesseract_lib=Path(lib), tessdata_dir=Path(tessdata)))
    rows = [run_case(name, image, ocr) for name, image in variants(args.fonts).items()]
    print(json.dumps({"date": time.strftime("%Y-%m-%d"), "cases": rows}, ensure_ascii=False,
                     indent=1))  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
