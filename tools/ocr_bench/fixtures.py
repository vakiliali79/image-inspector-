"""Render the small, committed OCR test fixtures (``tests/fixtures/ocr``), deterministic.

Usage::

    python -m tools.ocr_bench.fixtures tests/fixtures/ocr [--fonts /usr/share/fonts]

Same rendering as the benchmark (``generate.py``: Raqm shaping, OFL fonts). Writes the
PNGs and ``expected.json`` (ground-truth lines in reading order, SHA-256 of each PNG).
Rotated, blank and noise images are derived inside the tests, not committed.
"""

import argparse
import hashlib
import json
from pathlib import Path

from PIL import Image, ImageFilter

from tools.ocr_bench.generate import _font, render

Z = chr(0x200C)

FIXTURES: dict[str, dict[str, object]] = {
    "fa_lines": {
        "font": "vazirmatn",
        "rtl": True,
        "lines": [
            "گزارش بازدید از کارخانه",
            "کارگاه آموزشی در روز ۱۵ آذر ۱۴۰۳ برگزار شد",
            f"ما فردا به کتابخانه می{Z}رویم",
        ],
    },
    "en_lines": {
        "font": "dejavu",
        "rtl": False,
        "lines": ["Invoice number 48213", "Total amount: 1250 USD", "Thank you for your order"],
    },
    "mixed_lines": {
        "font": "vazirmatn",
        "rtl": True,
        "lines": ["نسخه جدید Python روی سرور نصب شد", "شماره تماس ۰۲۱۸۸۷۷۶۶۵۵ است"],
    },
    "fa_digits": {
        "font": "vazirmatn",
        "rtl": True,
        "lines": ["کد پستی ۱۲۳۴۵۶۷۸۹۰ ثبت شد"],
    },
}


def _two_columns(fonts: Path) -> tuple[Image.Image, list[str]]:
    """Two Persian columns with a wide gutter: reading order is right column first."""
    font = _font(fonts, "vazirmatn")
    right = ["ستون اول خط یک", "ستون اول خط دو"]
    left = ["ستون دوم خط یک", "ستون دوم خط دو"]
    r = render(right, rtl=True, font=font, width=520)
    l_img = render(left, rtl=True, font=font, width=520)
    page = Image.new("L", (520 * 2 + 160, max(r.height, l_img.height)), 255)
    page.paste(l_img, (0, 0))
    page.paste(r, (520 + 160, 0))
    return page, right + left


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--fonts", type=Path, default=Path("/usr/share/fonts"))
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    expected: dict[str, object] = {}
    images: dict[str, tuple[Image.Image, list[str]]] = {}
    for name, spec in FIXTURES.items():
        lines = list(spec["lines"])  # type: ignore[call-overload]
        font = _font(args.fonts, str(spec["font"]))
        images[name] = (render(lines, rtl=bool(spec["rtl"]), font=font, width=900), lines)
    images["two_columns_fa"] = _two_columns(args.fonts)
    # Unreadable: small text blurred far beyond recognition (ink is still visible).
    small, lines = images["fa_lines"]
    tiny = small.resize((small.width // 4, small.height // 4), Image.Resampling.BOX)
    images["unreadable_fa"] = (tiny.filter(ImageFilter.GaussianBlur(2.2)), lines)
    for name, (image, lines) in sorted(images.items()):
        path = args.out / f"{name}.png"
        image.save(path, format="PNG", optimize=True)
        expected[name] = {
            "lines": lines,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
    (args.out / "expected.json").write_text(
        json.dumps(expected, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
