"""Phase 5 synthetic classification benchmark (PHASE_5.md §6).

Usage::

    python -m tools.class_bench.run [--n 12] [--seed 5000] [--lib LIB --tessdata DIR]
                                    [--fonts DIR] [--json OUT]

For every category it generates ``n`` images from ``tests/support/class_images.py`` with
seeds starting at ``--seed`` (held out: the rule weights were tuned on seeds 0-1029) and
classifies each twice:

* ``ocr=truth``: with an OCR result built from the text the generator drew (no engine);
* ``ocr=engine``: with the real Tesseract result (when ``--lib``/``--tessdata`` are given).

With ``--fonts`` (a directory holding ``Vazirmatn-Regular.ttf``; Raqm required) it also
renders Persian invoices and certificates (``fa_invoice``, ``fa_document``) and runs
them through the real engine, to exercise the Persian lexicon end to end.

It reports the confusion matrix, per-class accuracy and the share of ``unknown``,
classifier time per image (classification only, OCR excluded) by input size, and peak
memory: the peak RSS above the resident image of a fresh process classifying
4000x3000 and 1200x1600 images (Linux: the peak is reset through /proc/self/clear_refs).

Every image is synthetic. The numbers show the rules respond to the evidence each
category is defined by; they are **not** accuracy on real photographs or screenshots.
"""

import argparse
import json
import platform
import random
import statistics
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from PIL import Image, ImageDraw, ImageFont

from image_inspector.classify import classify
from image_inspector.quality import analyse
from tests.support import class_images as ci

FA_INVOICE = [
    "فاکتور فروش",
    "فروشنده: فروشگاه نمونه",
    "شرح کالا    تعداد    قیمت",
    "چای    2    120,000",
    "برنج    1    850,000",
    "روغن    3    390,000",
    "مالیات    124,000",
    "جمع کل    1,484,000",
    "شماره پیگیری 482913",
]
FA_DOCUMENT = [
    "گواهی پایان دوره",
    "بدین وسیله گواهی می شود که",
    "دوره آموزشی مدیریت پروژه را",
    "در تاریخ 1402/05/12 با موفقیت",
    "به پایان رسانده است.",
    "شماره نامه 1234/5678",
    "اداره آموزش و پژوهش",
    "امضا و مهر",
]


def _persian(lines: list[str], fonts: Path, seed: int, narrow: bool) -> ci.Sample:
    rng = random.Random(seed)
    size = rng.randint(28, 36)
    font = ImageFont.truetype(
        str(fonts / "Vazirmatn-Regular.ttf"), size, layout_engine=ImageFont.Layout.RAQM
    )
    width = rng.choice([520, 600]) if narrow else rng.choice([1000, 1200])
    gap = round(size * rng.uniform(0.8, 1.1))
    height = max(round(width * (2.4 if narrow else 1.4)), 120 + len(lines) * (size + gap))
    tone = rng.randint(225, 248)
    image = Image.new("RGB", (width, height), (tone, tone, tone))
    draw = ImageDraw.Draw(image)
    y = 80
    for line in lines:
        box = draw.textbbox((0, 0), line, font=font, direction="rtl", language="fa")
        x = width - 40 - (box[2] - box[0]) - box[0]
        draw.text((x, y), line, font=font, fill=(20, 20, 20), direction="rtl", language="fa")
        y += size + gap
    label = "invoice_receipt" if lines is FA_INVOICE else "document"
    return ci.Sample(ci.add_noise(image, 3, seed), label)


def _engine(lib: str, tessdata: str) -> Any:
    from image_inspector.ocr.engine import OcrConfig, TesseractOcr

    return TesseractOcr(OcrConfig(tesseract_lib=Path(lib), tessdata_dir=Path(tessdata)))


def _run_case(sample: ci.Sample, ocr: Any) -> tuple[str, float]:
    quality = analyse(sample.image, ocr)
    started = time.perf_counter()
    result = classify(sample.image, ocr, quality)
    return result.label, (time.perf_counter() - started) * 1000


def _summary(rows: list[tuple[str, str]]) -> dict[str, Any]:
    labels = sorted({t for t, _ in rows})
    confusion = {t: dict(Counter(p for tt, p in rows if tt == t)) for t in labels}
    per_class = {
        t: {
            "n": sum(confusion[t].values()),
            "correct": confusion[t].get(t, 0),
            "unknown": confusion[t].get("unknown", 0) if t != "unknown" else 0,
            "wrong_class": sum(v for k, v in confusion[t].items() if k not in (t, "unknown")),
        }
        for t in labels
    }
    total = len(rows)
    correct = sum(1 for t, p in rows if t == p)
    wrong = sum(1 for t, p in rows if p not in (t, "unknown"))
    return {
        "n": total,
        "accuracy": round(correct / total, 4) if total else None,
        "wrong_class_rate": round(wrong / total, 4) if total else None,
        "per_class": per_class,
        "confusion": confusion,
    }


_MEMORY_PROBE = """
import os, sys, time
sys.path.insert(0, {root!r})
from PIL import Image
from image_inspector.classify import classify
from tests.support import class_images as ci


def status(key):
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith(key):
                return int(line.split()[1]) // 1024
    raise SystemExit("no " + key)


image = ci.photo(1).image.resize(({w}, {h}))
classify(image.resize((64, 64)))  # imports and caches
before = status("VmRSS")
with open("/proc/self/clear_refs", "w") as f:
    f.write("5")  # reset the peak (VmHWM) to the current RSS
t = time.perf_counter()
classify(image)
ms = (time.perf_counter() - t) * 1000
print(before, status("VmHWM"), round(ms, 1))
"""


def _memory(w: int, h: int) -> dict[str, float]:
    out = subprocess.run(  # noqa: S603 - our own interpreter, fixed script
        [sys.executable, "-c", _MEMORY_PROBE.format(root=str(ROOT), w=w, h=h)],
        capture_output=True,
        text=True,
        check=True,
        timeout=300,
    )
    base, peak, ms = out.stdout.split()
    return {
        "image": f"{w}x{h}",
        "rss_before_mib": int(base),  # interpreter, Pillow and the decoded image
        "peak_rss_mib": int(peak),  # peak while classifying (VmHWM after reset)
        "growth_mib": int(peak) - int(base),
        "classify_ms": float(ms),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--n", type=int, default=12)
    parser.add_argument("--seed", type=int, default=5000)
    parser.add_argument("--lib")
    parser.add_argument("--tessdata")
    parser.add_argument("--fonts", type=Path)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()

    engine = _engine(args.lib, args.tessdata) if args.lib and args.tessdata else None
    truth_rows: list[tuple[str, str]] = []
    engine_rows: list[tuple[str, str]] = []
    timings: dict[str, list[float]] = {}
    ocr_ms: list[float] = []
    for label, generate in ci.GENERATORS.items():
        for i in range(args.n):
            sample = generate(args.seed + i)
            truth_ocr = ci.ocr_for(sample) if (sample.rows or sample.ink_regions) else None
            predicted, ms = _run_case(sample, truth_ocr)
            truth_rows.append((label, predicted))
            mp = sample.image.width * sample.image.height / 1e6
            bucket = "<1 MP" if mp < 1 else ("1-2.5 MP" if mp < 2.5 else ">=2.5 MP")
            timings.setdefault(bucket, []).append(ms)
            if engine is not None:
                started = time.perf_counter()
                ocr = engine.recognise(sample.image)
                ocr_ms.append((time.perf_counter() - started) * 1000)
                engine_rows.append((label, _run_case(sample, ocr)[0]))
    persian_rows: list[tuple[str, str]] = []
    if engine is not None and args.fonts is not None:
        for i in range(args.n):
            for lines, narrow in ((FA_INVOICE, i % 2 == 0), (FA_DOCUMENT, False)):
                sample = _persian(lines, args.fonts, args.seed + i, narrow)
                ocr = engine.recognise(sample.image)
                name = "fa_invoice" if lines is FA_INVOICE else "fa_document"
                predicted = _run_case(sample, ocr)[0]
                persian_rows.append((name, predicted.replace(sample.label, name)))

    def stats(values: list[float]) -> dict[str, float]:
        ordered = sorted(values)
        return {
            "n": len(ordered),
            "median_ms": round(statistics.median(ordered), 1),
            "p95_ms": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], 1),
            "max_ms": round(ordered[-1], 1),
        }

    data: dict[str, Any] = {
        "synthetic": True,
        "note": "Synthetic images only; not a measure of real-world accuracy.",
        "seed": args.seed,
        "n_per_class": args.n,
        "host": {
            "python": platform.python_version(),
            "machine": platform.machine(),
            "processor": platform.processor() or "unknown",
        },
        "ocr_truth": _summary(truth_rows),
        "ocr_engine": _summary(engine_rows) if engine_rows else None,
        "persian_engine": _summary(persian_rows) if persian_rows else None,
        "classify_time": {k: stats(v) for k, v in sorted(timings.items())},
        "ocr_time_for_reference": stats(ocr_ms) if ocr_ms else None,
        "memory": [_memory(4000, 3000), _memory(1200, 1600)],
    }
    text = json.dumps(data, indent=1, ensure_ascii=False)
    if args.json:
        args.json.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
