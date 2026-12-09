"""Phase 4 synthetic quality benchmark (ACCEPTANCE_CRITERIA, Phase 4, second item).

Usage::

    python -m tools.quality_bench.run [--n 40] [--seed 7] [--lib LIB --tessdata DIR]
                                      [--json OUT] [--markdown OUT]

For every check it generates ``n`` documents with random, recorded variation (page size,
text size, paper tone, table or none, seed) and applies one degradation at a random
strength drawn from a stated range of *clearly visible* defects. A case counts as
detected when the matching issue is reported at medium severity or higher (any status).
Clean controls are the same kind of documents with no degradation; a check "fires" on a
control when it reports its issue at medium or higher.

Every image is synthetic. The rates show the checks respond to the defects they target on
images whose ground truth is known; they are **not** accuracy on real phone photos.

OCR input: the quality checks use the OCR result for text boxes. Here it is built from
the known text rows (``quality_images.ocr_for``), except for rotation, which can only be
measured with Tesseract's orientation detection: rotation runs the real engine when
``--lib``/``--tessdata`` are given and is skipped otherwise. The strength curves
(severity by degradation strength, including weak ones) are reported as well.
"""

import argparse
import io
import json
import random
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from PIL import Image

from image_inspector.quality import analyse
from image_inspector.quality.jpeg import JpegQuality, estimate
from image_inspector.quality.result import QualityResult
from tests.support import quality_images as qi

SEVERE = ("medium", "high", "critical")


@dataclass
class Case:
    image: Image.Image
    rows: list[qi.Box]
    jpeg: JpegQuality | None = None
    truth: float = 0.0  # e.g. the true skew angle
    strength: float = 0.0


def _doc(rng: random.Random) -> qi.Doc:
    size = rng.choice([(900, 1200), (1200, 1600), (1500, 2000), (2400, 3200)])
    scale = size[0] / 1200
    return qi.document(
        size,
        text_size=max(14, round(rng.uniform(22, 40) * scale)),
        page=rng.randint(205, 245),
        table=rng.choice([None, rng.randint(40, 120)]),
        seed=rng.randint(1, 10_000),
    )


def _cut_through_text(doc: qi.Doc, side: str, rng: random.Random) -> float:
    w, h = doc.image.size
    rows = doc.line_boxes
    if side in ("top", "bottom"):
        k = rng.randrange(len(rows) // 4, max(len(rows) // 4 + 1, 3 * len(rows) // 4))
        middle = (rows[k][1] + rows[k][3]) / 2
        return middle / h if side == "top" else 1 - middle / h
    left = min(r[0] for r in rows)
    right = max(r[2] for r in rows)
    x = rng.uniform(left + 0.15 * (right - left), left + 0.35 * (right - left))
    if side == "left":
        return x / w
    return 1 - (right - (x - left)) / w


def make(check: str, rng: random.Random) -> Case:
    doc = _doc(rng)
    img, rows = doc.image, list(doc.line_boxes)
    if check == "control":
        return Case(img, rows)
    if check == "blur":
        line = (rows[0][3] - rows[0][1]) if rows else 20
        s = rng.uniform(0.15, 0.35)  # Gaussian sigma as a share of the text height
        return Case(qi.blur(img, s * line), rows, strength=s)
    if check == "dark":
        g = rng.uniform(0.12, 0.40)
        return Case(qi.exposure(img, g), rows, strength=g)
    if check == "overexposed":
        o = rng.uniform(140, 200)
        return Case(qi.exposure(img, 1.0, o), rows, strength=o)
    if check == "low_contrast":
        f = rng.uniform(0.12, 0.35)
        return Case(qi.contrast(img, f, rng.uniform(120, 190)), rows, strength=f)
    if check == "resolution":
        short = rng.randint(150, 470)
        small = qi.downscale(img, short)
        k = small.width / img.width
        rows = [tuple(round(v * k) for v in r) for r in rows]  # type: ignore[misc]
        return Case(small, rows, strength=short)
    if check == "skew":
        a = rng.choice([-1, 1]) * rng.uniform(3, 15)
        fill = int(img.getpixel((2, 2))[0])  # type: ignore[index]  # table, or the page
        return Case(qi.skew(img, a, fill), [], truth=a, strength=abs(a))
    if check == "crop":
        side = rng.choice(["left", "right", "top", "bottom"])
        f = _cut_through_text(doc, side, rng)
        return Case(qi.crop_side(img, side, f), qi.crop_rows(doc.line_boxes, img.size, side, f),
                    strength=f)  # fmt: skip
    if check == "jpeg":
        q = rng.randint(5, 45)
        buffer = io.BytesIO()
        img.save(buffer, "JPEG", quality=q)
        with Image.open(buffer) as opened:
            jpeg = estimate(opened.quantization)  # type: ignore[attr-defined]
            decoded = opened.convert("RGB")
        return Case(decoded, rows, jpeg=jpeg, truth=q, strength=q)
    if check == "glare":
        doc = qi.document(doc.image.size, page=rng.randint(195, 225), seed=rng.randint(1, 999))
        r = rng.uniform(0.06, 0.2)
        centre = (rng.uniform(0.3, 0.7), rng.uniform(0.25, 0.75))
        return Case(qi.glare(doc.image, centre, r), list(doc.line_boxes), strength=r)
    if check == "rotation":
        d = rng.choice([90, 180, 270])
        return Case(qi.rotate_quarter(img, d), [], truth=d, strength=d)
    raise ValueError(check)


ISSUES: dict[str, tuple[str, ...]] = {
    "blur": ("blur",),
    "dark": ("underexposed",),
    "overexposed": ("overexposed",),
    "low_contrast": ("low_contrast",),
    "resolution": ("low_resolution",),
    "skew": ("skewed",),
    "crop": ("text_cut_at_edge", "document_edge_cut"),
    "jpeg": ("jpeg_low_quality",),
    "glare": ("glare",),
    "rotation": ("rotated",),
}
# Rotation is auto-corrected, so it is always reported at low severity by design: the
# acceptance criterion's "medium or higher" cannot apply; detection there means reported.
MIN_SEVERITY: dict[str, tuple[str, ...]] = {"rotation": ("low", *SEVERE)}


def evaluate(n: int, seed: int, engine: Any) -> dict[str, Any]:
    rng = random.Random(seed)
    out: dict[str, Any] = {"n": n, "seed": seed, "checks": {}, "controls": {}}
    timings: list[float] = []
    checks = [c for c in ISSUES if c != "rotation" or engine is not None]
    for check in checks:
        rows: list[dict[str, Any]] = []
        for _ in range(n):
            case = make(check, rng)
            result = _run(case, engine if check == "rotation" else None, timings)
            hit = [i for i in result.issues if i.type in ISSUES[check]]
            levels = MIN_SEVERITY.get(check, SEVERE)
            row: dict[str, Any] = {
                "strength": round(case.strength, 3),
                "detected": any(i.severity in levels for i in hit),
                "status": hit[0].status if hit else None,
                "severity": hit[0].severity if hit else None,
                "regions": bool(hit and hit[0].regions),
            }
            if check == "skew" and hit:
                row["error"] = round(abs(hit[0].metrics["angle"] - case.truth), 2)
            rows.append(row)
        out["checks"][check] = _summary(rows)
    controls = [make("control", rng) for _ in range(n)]
    fired: dict[str, int] = {c: 0 for c in ISSUES}
    for case in controls:
        result = _run(case, None, timings)
        for check, types in ISSUES.items():
            if any(i.type in types and i.severity in SEVERE for i in result.issues):
                fired[check] += 1
    out["controls"] = {c: {"fired": k, "n": n, "quiet_rate": round(1 - k / n, 3)}
                       for c, k in fired.items()}  # fmt: skip
    out["timing_ms"] = {
        "median": round(sorted(timings)[len(timings) // 2] * 1000),
        "max": round(max(timings) * 1000),
    }
    return out


def _run(case: Case, engine: Any, timings: list[float]) -> QualityResult:
    ocr = engine.recognise(case.image) if engine is not None else (
        qi.ocr_for(case.image.size, case.rows) if case.rows else None
    )  # fmt: skip
    started = time.perf_counter()
    result = analyse(case.image, ocr, case.jpeg)
    timings.append(time.perf_counter() - started)
    return result


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    summary: dict[str, Any] = {
        "n": n,
        "detected": sum(r["detected"] for r in rows),
        "detection_rate": round(sum(r["detected"] for r in rows) / n, 3),
        "status_detected": sum(r["status"] == "detected" for r in rows),
        "with_regions": sum(r["regions"] for r in rows),
        "missed_strengths": sorted(r["strength"] for r in rows if not r["detected"]),
    }
    errors = [r["error"] for r in rows if "error" in r]
    if errors:
        summary["skew_error_max"] = max(errors)
        summary["skew_within_2deg"] = sum(e <= 2 for e in errors)
    return summary


def curves(engine_free_points: int = 6) -> dict[str, list[tuple[float, str | None]]]:
    """Severity by strength on one fixed document (including weak strengths)."""
    doc = qi.document()
    rows = list(doc.line_boxes)
    line = rows[0][3] - rows[0][1]
    steps: dict[str, tuple[list[float], Callable[[float], Case]]] = {
        "blur sigma/text height": (
            [0.02, 0.05, 0.08, 0.12, 0.18, 0.3],
            lambda s: Case(qi.blur(doc.image, s * line), rows),
        ),
        "dark gain": (
            [0.9, 0.7, 0.55, 0.4, 0.25, 0.12],
            lambda g: Case(qi.exposure(doc.image, g), rows),
        ),
        "overexposure offset": (
            [20, 60, 100, 130, 160, 200],
            lambda o: Case(qi.exposure(doc.image, 1, o), rows),
        ),
        "contrast factor": (
            [0.9, 0.7, 0.5, 0.35, 0.2, 0.1],
            lambda f: Case(qi.contrast(doc.image, f, 170), rows),
        ),
        "skew degrees": ([0.5, 1, 2, 4, 8, 15], lambda a: Case(qi.skew(doc.image, a), [])),
    }
    out: dict[str, list[tuple[float, str | None]]] = {}
    for name, (points, build) in steps.items():
        out[name] = []
        for p in points[:engine_free_points]:
            case = build(p)
            result = _run(case, None, [])
            sev = max((i.severity for i in result.issues), key=SEVERE_ORDER.index, default=None)
            out[name].append((p, sev))
    return out


SEVERE_ORDER = ["low", "medium", "high", "critical"]


def markdown(data: dict[str, Any]) -> str:
    lines = [
        f"Synthetic set: n={data['n']} per check, seed {data['seed']}.",
        "",
        "| Check | Detected (>= medium) | Rate | Status `detected` | With regions "
        "| Missed strengths |",
        "|---|---|---|---|---|---|",
    ]
    for check, s in data["checks"].items():
        lines.append(
            f"| {check} | {s['detected']}/{s['n']} | {s['detection_rate']:.0%} | "
            f"{s['status_detected']}/{s['n']} | {s['with_regions']}/{s['n']} | "
            f"{', '.join(str(x) for x in s['missed_strengths']) or '-'} |"
        )
    lines += ["", "| Check | Clean controls quiet (no issue >= medium) |", "|---|---|"]
    for check, c in data["controls"].items():
        lines.append(f"| {check} | {c['n'] - c['fired']}/{c['n']} ({c['quiet_rate']:.0%}) |")
    if "skew" in data["checks"]:
        s = data["checks"]["skew"]
        lines += ["", f"Skew angle error: max {s.get('skew_error_max')} deg; "
                  f"{s.get('skew_within_2deg')}/{s['n']} within 2 deg."]  # fmt: skip
    t = data["timing_ms"]
    lines += ["", f"Analysis time per image: median {t['median']} ms, max {t['max']} ms."]
    lines += ["", "Severity by strength (one fixed document):", ""]
    for name, points in data["curves"].items():
        lines.append(f"- {name}: " + ", ".join(f"{p}: {s or 'none'}" for p, s in points))
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--n", type=int, default=40)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--lib")
    parser.add_argument("--tessdata")
    parser.add_argument("--json", type=Path)
    parser.add_argument("--markdown", type=Path)
    args = parser.parse_args()
    engine = None
    if args.lib and args.tessdata:
        from image_inspector.ocr.engine import OcrConfig, TesseractOcr

        config = OcrConfig(tesseract_lib=Path(args.lib), tessdata_dir=Path(args.tessdata))
        engine = TesseractOcr(config)
    data = evaluate(args.n, args.seed, engine)
    data["curves"] = curves()
    data["rotation_engine"] = engine is not None
    text = markdown(data)
    print(text)
    if args.json:
        args.json.write_text(json.dumps(data, indent=1), encoding="utf-8")
    if args.markdown:
        args.markdown.write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
