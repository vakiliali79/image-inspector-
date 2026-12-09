"""Image quality analysis: runs every check and assembles the :class:`QualityResult`.

``analyse(image, ocr, jpeg)`` is called in the worker after OCR (pipeline/ocr_pipeline.py)
on the decoded, EXIF-corrected RGB image. The OCR result, when there is one, supplies the
page orientation (Tesseract OSD), text boxes, text height and unreadable regions.

Principles (PHASE_4.md §2):
- Each check reports an outcome even when it finds nothing, so "not checked" is never
  confused with "no problem".
- ``detected`` needs clear evidence; otherwise an indication is ``possible``. Blur,
  glare and cropping are only ``detected`` when two independent signals agree or the
  measurement is far beyond its threshold.
- Confidence values are heuristic strengths of evidence, not calibrated probabilities.
- Nothing here stores or logs pixels or text. The analysis only assesses the image; it
  never creates, approves or posts anything (no I/O at all).
"""

import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from image_inspector.quality import metrics as m
from image_inspector.quality import thresholds as t
from image_inspector.quality.jpeg import JpegQuality
from image_inspector.quality.result import (
    MAX_REGIONS,
    SCHEMA_VERSION,
    SEVERITIES,
    Box,
    QualityCheck,
    QualityIssue,
    QualityResult,
)

if TYPE_CHECKING:
    from PIL import Image

    from image_inspector.ocr.result import OcrResult

_RANK = {name: i for i, name in enumerate(SEVERITIES)}


@dataclass
class _Context:
    image: "Image.Image"
    work: m.Work
    ocr: "OcrResult | None"
    jpeg: JpegQuality | None
    lum: m.Luminance
    sharp: m.Sharpness
    blank: bool = False
    ink: "Image.Image | None" = None
    ink_fraction: float = 0.0
    text_like: bool = False
    page: "_Page | None" = None
    checks: list[QualityCheck] = field(default_factory=list)
    issues: list[QualityIssue] = field(default_factory=list)

    def to_original(self, box: tuple[float, float, float, float]) -> Box | None:
        s = self.work.scale
        x0 = max(0, min(self.work.width - 1, int(box[0] / s)))
        y0 = max(0, min(self.work.height - 1, int(box[1] / s)))
        x1 = max(x0 + 1, min(self.work.width, round(box[2] / s)))
        y1 = max(y0 + 1, min(self.work.height, round(box[3] / s)))
        return (x0, y0, x1, y1)

    def clip(self, regions: tuple[Box, ...]) -> tuple[Box, ...]:
        """Clip to the image and drop empty boxes (OCR boxes may reach past the edge)."""
        w, h = self.work.width, self.work.height
        out: list[Box] = []
        for x0, y0, x1, y1 in regions:
            box = (max(0, x0), max(0, y0), min(w, x1), min(h, y1))
            if box[0] < box[2] and box[1] < box[3] and box not in out:
                out.append(box)
        return tuple(out[:MAX_REGIONS])

    def add(
        self, check: str, outcome: str, metrics: Mapping[str, float], reason: str | None = None
    ) -> None:
        rounded = {k: round(float(v), 4) for k, v in metrics.items()}
        self.checks.append(QualityCheck(check, outcome, reason, rounded))  # type: ignore[arg-type]

    def issue(
        self,
        issue_type: str,
        status: str,
        severity: str,
        confidence: float,
        metrics: Mapping[str, float],
        regions: tuple[Box, ...] = (),
        explanation: str | None = None,
    ) -> None:
        rounded = {k: round(float(v), 4) for k, v in metrics.items()}
        self.issues.append(
            QualityIssue(
                type=issue_type,
                status=status,  # type: ignore[arg-type]
                severity=severity,  # type: ignore[arg-type]
                confidence=round(max(0.0, min(1.0, confidence)), 2),
                explanation=explanation or issue_type,
                suggestion=issue_type,
                regions=self.clip(regions),
                metrics=rounded,
            )
        )


def _bump(severity: str) -> str:
    return SEVERITIES[min(len(SEVERITIES) - 1, _RANK[severity] + 1)]


def _intersects(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


# ------------------------------------------------------------------ content


def _content(c: _Context) -> None:
    structure = m.structure_spread(c.work.gray)
    metrics = {"structure": structure, "detail": c.sharp.detail, "mean": c.lum.mean}
    c.blank = structure < t.BLANK_MAX_STRUCTURE
    if c.ocr is not None and c.ocr.text_detected:
        c.blank = False  # text was read: not blank, however faint
    if c.blank:
        c.add("content", "issue", metrics)
        c.issue("blank_image", "detected", "critical", 0.9, metrics)
    else:
        c.add("content", "ok", metrics)


# ------------------------------------------------------------------ blur


def _text_blur(c: _Context) -> float | None:
    """Re-blur ratio on the OCR text region, at a scale with ~32 px line height."""
    from PIL import Image

    ocr = c.ocr
    if ocr is None or not ocr.lines:
        return None
    readable = [line for line in ocr.lines if line.tier != "unreadable"] or list(ocr.lines)
    heights = sorted(line.box[3] - line.box[1] for line in readable)
    median = heights[len(heights) // 2]
    if median < 4:
        return None
    x0 = min(line.box[0] for line in readable)
    y0 = min(line.box[1] for line in readable)
    x1 = max(line.box[2] for line in readable)
    y1 = max(line.box[3] for line in readable)
    if x1 - x0 < 8 or y1 - y0 < 8:
        return None
    crop = c.image.crop((x0, y0, x1, y1)).convert("L")
    scale = min(1.0, t.TEXT_BLUR_LINE_HEIGHT / median)
    longest = max(crop.size) * scale
    if longest > m.WORK_MAX_SIDE:
        scale *= m.WORK_MAX_SIDE / longest
    if scale < 1.0:
        size = (max(8, round(crop.width * scale)), max(8, round(crop.height * scale)))
        crop = crop.resize(size, Image.Resampling.BOX)
    return m.reblur(crop).blur


def _blur(c: _Context) -> None:
    if c.blank:
        c.add("blur", "not_applicable", {}, "blank")
        return
    whole = c.sharp.blur
    text = _text_blur(c)
    value = text if text is not None else whole
    metrics: dict[str, float] = {"blur_whole": whole, "detail": c.sharp.detail}
    if text is not None:
        metrics["blur_text"] = text
    severity = t.severity_larger_worse(value, t.BLUR_SEVERITY)
    if severity is None:
        c.add("blur", "ok", metrics)
        return
    low = t.BLUR_SEVERITY[0]
    far = value >= low + t.BLUR_DETECTED_MARGIN
    agree = text is not None and whole >= low - 0.04
    detected = far or agree
    confidence = min(0.95, 0.5 + (value - low) * 3 + (0.15 if agree else 0.0))
    status = "detected" if detected else "possible"
    c.add("blur", "issue" if detected else "possible", metrics)
    c.issue("blur", status, severity, confidence, metrics,
            explanation="blur_text" if text is not None else "blur")  # fmt: skip


# ------------------------------------------------------------------ exposure, contrast


def _exposure(c: _Context) -> None:
    lum = c.lum
    metrics = {"mean": lum.mean, "p1": lum.p1, "p99": lum.p99,
               "clip_low": lum.clip_low, "clip_high": lum.clip_high}  # fmt: skip
    if c.blank:
        if lum.mean < t.BLANK_DARK_MEAN:
            c.add("exposure", "issue", metrics)
            c.issue("underexposed", "detected", "critical", 0.8, metrics)
        else:
            c.add("exposure", "not_applicable", metrics, "blank")
        return
    if lum.mean < t.UNDER_MAX_MEAN:
        severity = t.severity_smaller_worse(lum.p99, t.UNDER_P99)
        if severity is not None:
            margin = (t.UNDER_P99[0] - lum.p99) / t.UNDER_P99[0]
            c.add("exposure", "issue", metrics)
            c.issue("underexposed", "detected", severity, 0.6 + margin * 0.4, metrics)
            return
    if lum.mean > t.OVER_MIN_MEAN and lum.p99 >= t.OVER_MIN_P99:
        severity = t.severity_larger_worse(lum.p1, t.OVER_P1)
        if severity is not None:
            margin = (lum.p1 - t.OVER_P1[0]) / (255 - t.OVER_P1[0])
            c.add("exposure", "issue", metrics)
            c.issue("overexposed", "detected", severity, 0.6 + margin * 0.4, metrics)
            return
    c.add("exposure", "ok", metrics)


def _contrast(c: _Context) -> None:
    spread = c.lum.p99 - c.lum.p1
    metrics = {"spread": spread, "std": c.lum.std}
    if c.blank:
        c.add("contrast", "not_applicable", metrics, "blank")
        return
    severity = t.severity_smaller_worse(spread, t.CONTRAST_SPREAD)
    if severity is None:
        c.add("contrast", "ok", metrics)
        return
    if any(i.check == "exposure" for i in c.issues):
        # Too dark / too bright already explains a narrow range: one issue, not two.
        metrics["explained_by_exposure"] = 1.0
        c.add("contrast", "ok", metrics)
        return
    margin = (t.CONTRAST_SPREAD[0] - spread) / t.CONTRAST_SPREAD[0]
    c.add("contrast", "issue", metrics)
    c.issue("low_contrast", "detected", severity, 0.6 + margin * 0.4, metrics)


# ------------------------------------------------------------------ resolution


def _resolution(c: _Context) -> None:
    w, h = c.work.width, c.work.height
    short = min(w, h)
    metrics: dict[str, float] = {"width": w, "height": h, "megapixels": w * h / 1e6}
    found = False
    severity = t.severity_smaller_worse(short, t.SHORT_SIDE)
    if severity is not None:
        c.issue("low_resolution", "detected", severity, 1.0, {"short_side": short})
        found = True
    ocr = c.ocr
    if ocr is not None and ocr.lines:
        readable = [line for line in ocr.lines if line.tier != "unreadable"] or list(ocr.lines)
        heights = sorted(line.box[3] - line.box[1] for line in readable)
        median = float(heights[len(heights) // 2])
        metrics["text_line_height"] = median
        text_severity = t.severity_smaller_worse(median, t.TEXT_LINE_HEIGHT)
        if text_severity is not None:
            c.issue("small_text", "detected", text_severity, 0.8, {"text_line_height": median})
            found = True
    c.add("resolution", "issue" if found else "ok", metrics)


# ------------------------------------------------------------------ rotation, skew


def _rotation(c: _Context) -> None:
    ocr = c.ocr
    if ocr is None:
        c.add("rotation", "not_applicable", {}, "no_ocr")
        return
    if ocr.orientation_source == "disabled":
        c.add("rotation", "not_applicable", {}, "no_ocr")
        return
    if not ocr.text_detected:
        c.add("rotation", "not_applicable", {}, "no_text")
        return
    if ocr.orientation_source == "none":
        c.add("rotation", "not_applicable", {}, "orientation_unknown")
        return
    metrics: dict[str, float] = {"degrees": ocr.orientation_degrees}
    if ocr.orientation_degrees == 0:
        c.add("rotation", "ok", metrics)
        return
    # OCR has already turned the page upright, so the severity is low. The rotation is
    # "detected" only when OSD was sure at the first attempt and the text read after
    # rotating it is mostly legible; a decision made on the second attempt (a 90-degree
    # probe) or followed by poor recognition can be OSD's own mistake (seen on blurred
    # pages), so it is reported as possible.
    metrics["ocr_confidence"] = ocr.stats.mean_confidence
    detected = (
        ocr.orientation_source == "osd" and ocr.stats.mean_confidence >= t.ROTATION_MIN_OCR_CONF
    )
    c.add("rotation", "issue" if detected else "possible", metrics)
    c.issue("rotated", "detected" if detected else "possible", "low", 0.8 if detected else 0.45,
            metrics, explanation=f"rotated_{ocr.orientation_degrees}")  # fmt: skip


def _skew(c: _Context) -> None:
    if c.blank:
        c.add("skew", "not_applicable", {}, "blank")
        return
    if c.ocr is not None and not c.ocr.text_detected:
        c.add("skew", "not_applicable", {}, "no_text")
        return
    gray = c.work.gray
    if c.page is not None and c.page.touching == 0:
        # Measure inside the visible page, so the page border and table do not dominate.
        x0, y0, x1, y1 = c.page.work_box
        dx, dy = (x1 - x0) // 20, (y1 - y0) // 20
        gray = gray.crop((x0 + dx, y0 + dy, x1 - dx, y1 - dy))
    if c.ocr is not None and c.ocr.orientation_degrees:
        gray = gray.rotate(c.ocr.orientation_degrees, expand=True)
    mask, fraction = m.ink_fraction(gray)
    low, high = t.TEXT_LIKE_INK
    if not low <= fraction <= high:
        c.add("skew", "not_applicable", {"ink_fraction": fraction}, "not_text_like")
        return
    skew = m.skew_search(mask, t.SKEW_MAX_ANGLE)
    metrics = {"angle": skew.angle, "peak": skew.peak}
    if c.ocr is not None:
        metrics["ocr_deskew"] = c.ocr.skew_degrees
    if skew.peak < t.SKEW_MIN_PEAK:
        c.add("skew", "not_applicable", metrics, "not_text_like")
        return
    severity = t.severity_larger_worse(abs(skew.angle), t.SKEW_SEVERITY)
    if severity is None:
        c.add("skew", "ok", metrics)
        return
    detected = skew.peak >= t.SKEW_DETECTED_PEAK
    c.add("skew", "issue" if detected else "possible", metrics)
    c.issue("skewed", "detected" if detected else "possible", severity,
            min(0.95, 0.4 + skew.peak), metrics)  # fmt: skip


# ------------------------------------------------------------------ page and glare


@dataclass(frozen=True, slots=True)
class _Page:
    work_box: tuple[int, int, int, int]  # bounding box of the page, working copy
    sides: tuple[str, ...]  # image sides the page runs into
    touching: int


def _find_page(c: _Context) -> "_Page | None":
    """A light page against a clearly darker surround (table, background), if any."""
    from PIL import Image, ImageFilter

    gray = c.work.gray
    factor = min(1.0, t.PAGE_MAX_SIDE / max(gray.size))
    size = (max(8, round(gray.width * factor)), max(8, round(gray.height * factor)))
    tiny = gray.resize(size, Image.Resampling.BOX).filter(ImageFilter.BoxBlur(2))
    threshold = m.otsu(tiny)
    hist = tiny.histogram()
    dark_n, bright_n = sum(hist[: threshold + 1]), sum(hist[threshold + 1 :])
    total = dark_n + bright_n
    if not dark_n or not bright_n:
        return None
    share = bright_n / total
    dark_mean = sum(i * v for i, v in enumerate(hist[: threshold + 1])) / dark_n
    bright_mean = sum(i * v for i, v in enumerate(hist) if i > threshold) / bright_n
    if not t.PAGE_FRACTION[0] <= share <= t.PAGE_FRACTION[1]:
        return None
    if bright_mean - dark_mean < t.PAGE_MIN_CONTRAST:
        return None
    mask = m.threshold_mask(tiny, threshold + 1)
    comps = m.components(mask, 1)
    if not comps or comps[0][0] < t.PAGE_FRACTION[0] * total:
        return None
    cells, (x0, y0, x1, y1) = comps[0]
    if cells < t.PAGE_MIN_FILL * (x1 - x0) * (y1 - y0):
        return None  # not a compact, page-like shape
    w, h = tiny.size
    data = mask.tobytes()
    borders = {
        "top": [data[x] for x in range(w)],
        "bottom": [data[(h - 1) * w + x] for x in range(w)],
        "left": [data[y * w] for y in range(h)],
        "right": [data[y * w + w - 1] for y in range(h)],
    }
    reach = {"top": y0 == 0, "bottom": y1 == h, "left": x0 == 0, "right": x1 == w}
    sides = tuple(
        side
        for side, values in borders.items()
        if reach[side] and sum(1 for v in values if v) / len(values) >= t.PAGE_SIDE_TOUCH
    )
    border_all = [v for values in borders.values() for v in values]
    surround = sum(1 for v in border_all if not v) / len(border_all)
    if surround < t.PAGE_MIN_SURROUND:
        return None  # no visible background: the page fills the frame, nothing to judge
    inv = 1 / factor
    work_box = (int(x0 * inv), int(y0 * inv), round(x1 * inv), round(y1 * inv))
    return _Page(work_box, sides, len(sides))


def _glare(c: _Context) -> None:
    from PIL import ImageChops

    if c.blank:
        c.add("glare", "not_applicable", {}, "blank")
        return
    if not c.text_like and c.page is None:
        c.add("glare", "not_applicable", {}, "not_text_like")
        return
    _, s, v = c.work.rgb.convert("HSV").split()
    mask = ImageChops.multiply(
        m.threshold_mask(v, t.GLARE_MIN_VALUE), m.threshold_mask(s, 0, t.GLARE_MAX_SATURATION)
    )
    gray = c.work.gray
    page_gray = gray.crop(c.page.work_box) if c.page is not None else None
    background = m.luminance(page_gray).p50 if page_gray is not None else c.lum.p50
    metrics: dict[str, float] = {"background": background, "clip_high": c.lum.clip_high}
    if background > t.GLARE_MAX_BACKGROUND:
        c.add("glare", "not_applicable", metrics, "white_background")
        return
    cell = max(2, round(max(gray.size) / t.GLARE_GRID_CELLS))
    grid = m.to_grid(mask, cell)
    cells = grid.width * grid.height
    min_cells = max(2, round(t.GLARE_MIN_AREA * cells))
    comps = m.components(grid, min_cells)
    if not comps:
        c.add("glare", "ok", metrics)
        return
    area = sum(n for n, _ in comps) / cells
    regions = tuple(
        r
        for _, (x0, y0, x1, y1) in comps
        if (r := c.to_original((x0 * cell, y0 * cell, x1 * cell, y1 * cell))) is not None
    )
    text_boxes: list[Box] = []
    if c.ocr is not None:
        text_boxes = [line.box for line in c.ocr.lines] + [u.box for u in c.ocr.unreadable]
    over_text = any(_intersects(r, b) for r in regions for b in text_boxes)
    on_page = c.page is not None and any(
        _intersects(r, c.to_original(c.page.work_box) or (0, 0, 0, 0)) for r in regions
    )
    margin = t.GLARE_MIN_VALUE - background
    metrics.update({"area": area, "regions": len(regions), "over_text": float(over_text)})
    severity = t.severity_larger_worse(area, t.GLARE_AREA) or "low"
    if over_text:
        severity = _bump(severity)
    detected = margin >= t.GLARE_DETECTED_MARGIN and (over_text or on_page)
    confidence = min(0.95, 0.35 + margin / 100 + (0.15 if over_text else 0.0))
    c.add("glare", "issue" if detected else "possible", metrics)
    c.issue("glare", "detected" if detected else "possible", severity, confidence, metrics,
            regions, explanation="glare_text" if over_text else "glare")  # fmt: skip


# ------------------------------------------------------------------ cropping


def _edge_sides(box: Box, w: int, h: int, k: int) -> list[str]:
    sides = []
    if box[0] <= k:
        sides.append("left")
    if box[2] >= w - k:
        sides.append("right")
    if box[1] <= k:
        sides.append("top")
    if box[3] >= h - k:
        sides.append("bottom")
    return sides


def _ink_at_edge(c: _Context, box: Box, side: str) -> bool:
    """Does ink reach the image edge next to this box (the edge cuts through text)?"""
    from PIL import ImageStat

    if c.ink is None:
        return False
    s = c.work.scale
    w, h = c.ink.size
    x0, y0 = int(box[0] * s), int(box[1] * s)
    x1, y1 = max(x0 + 1, round(box[2] * s)), max(y0 + 1, round(box[3] * s))
    strip = {
        "left": (0, y0, 2, y1),
        "right": (w - 2, y0, w, y1),
        "top": (x0, 0, x1, 2),
        "bottom": (x0, h - 2, x1, h),
    }[side]
    region = c.ink.crop(strip)
    return ImageStat.Stat(region).mean[0] / 255 >= t.EDGE_INK_FRACTION


def _cropping(c: _Context) -> None:
    if c.blank:
        c.add("cropping", "not_applicable", {}, "blank")
        return
    w, h = c.work.width, c.work.height
    k = max(2, round(t.EDGE_MARGIN_FRACTION * min(w, h)))
    metrics: dict[str, float] = {}
    found = False
    text_sides: dict[str, list[Box]] = {}
    cut_sides: set[str] = set()
    uncertain_words: dict[str, int] = {}
    if c.ocr is not None and c.ocr.text_detected:
        frame = (0, 0, w, h)
        for line in c.ocr.lines:
            for word in line.words:
                if not _intersects(word.box, frame):
                    continue  # not in this image's frame: ignore rather than guess
                for side in _edge_sides(word.box, w, h, k):
                    text_sides.setdefault(side, []).append(word.box)
                    if word.tier != "confident":
                        uncertain_words[side] = uncertain_words.get(side, 0) + 1
                    if _ink_at_edge(c, word.box, side):
                        cut_sides.add(side)
        for region in c.ocr.unreadable:
            if region.reason == "not_recognised" and _intersects(region.box, frame):
                for side in _edge_sides(region.box, w, h, k):
                    text_sides.setdefault(side, []).append(region.box)
                    uncertain_words[side] = uncertain_words.get(side, 0) + 1
    if text_sides:
        boxes_per_side = {side: boxes for side, boxes in text_sides.items()}
        detected_sides = [
            side
            for side, boxes in boxes_per_side.items()
            if side in cut_sides and (uncertain_words.get(side, 0) > 0 or len(boxes) >= 2)
        ]
        count = sum(len(b) for b in boxes_per_side.values())
        regions = tuple(
            (min(b[0] for b in boxes), min(b[1] for b in boxes),
             max(b[2] for b in boxes), max(b[3] for b in boxes))
            for boxes in boxes_per_side.values()
        )  # fmt: skip
        detected = bool(detected_sides)
        severity = "medium" if detected else "low"
        if count >= 3 and detected:
            severity = "high"
        issue_metrics = {"sides": len(boxes_per_side), "items": count,
                         "edge_cuts_ink": float(bool(cut_sides))}  # fmt: skip
        metrics.update(issue_metrics)
        c.issue("text_cut_at_edge", "detected" if detected else "possible", severity,
                0.8 if detected else 0.45, issue_metrics, regions)  # fmt: skip
        found = True
    page = c.page
    if page is not None and c.text_like:
        metrics["page_sides_cut"] = page.touching
        if page.touching:
            agree = [s for s in page.sides if s in text_sides]
            s = c.work.scale
            x0, y0, x1, y1 = (round(v / s) for v in page.work_box)
            band_w, band_h = max(1, w // 50), max(1, h // 50)
            strips = {
                "left": (0, y0, band_w, y1),
                "right": (w - band_w, y0, w, y1),
                "top": (x0, 0, x1, band_h),
                "bottom": (x0, h - band_h, x1, h),
            }
            regions = tuple(
                (max(0, a), max(0, b), min(w, cc), min(h, d))
                for side in page.sides
                for a, b, cc, d in [strips[side]]
                if min(w, cc) > max(0, a) and min(h, d) > max(0, b)
            )
            detected = bool(agree)
            page_metrics = {"sides": page.touching, "sides_with_text": len(agree)}
            c.issue("document_edge_cut", "detected" if detected else "possible",
                    "high" if detected else "medium", 0.8 if detected else 0.55,
                    page_metrics, regions)  # fmt: skip
            found = True
    if not found:
        if c.ocr is None and c.page is None:
            c.add("cropping", "not_applicable", metrics, "no_ocr")
        elif not c.text_like and c.page is None:
            c.add("cropping", "not_applicable", metrics, "not_text_like")
        else:
            c.add("cropping", "ok", metrics)
        return
    detected_any = any(
        i.status == "detected"
        for i in c.issues
        if i.type in ("text_cut_at_edge", "document_edge_cut")
    )
    c.add("cropping", "issue" if detected_any else "possible", metrics)


# ------------------------------------------------------------------ JPEG


def _jpeg(c: _Context) -> None:
    if c.jpeg is None:
        c.add("jpeg", "not_applicable", {}, "not_jpeg")
        return
    metrics = {"quality": c.jpeg.quality, "exact": float(c.jpeg.exact)}
    severity = t.severity_smaller_worse(c.jpeg.quality, t.JPEG_QUALITY)
    if severity is None:
        c.add("jpeg", "ok", metrics)
        return
    status = "detected" if c.jpeg.exact else "possible"
    c.add("jpeg", "issue" if c.jpeg.exact else "possible", metrics)
    c.issue("jpeg_low_quality", status, severity, 0.9 if c.jpeg.exact else 0.6, metrics)


# ------------------------------------------------------------------ entry point


def analyse(
    image: "Image.Image", ocr: "OcrResult | None" = None, jpeg: JpegQuality | None = None
) -> QualityResult:
    started = time.monotonic()
    work = m.working_copy(image)
    c = _Context(image, work, ocr, jpeg, m.luminance(work.gray), m.reblur(work.gray))
    _content(c)
    if not c.blank:
        c.ink, c.ink_fraction = m.ink_fraction(work.gray)
        low, high = t.TEXT_LIKE_INK
        if ocr is not None:
            c.text_like = ocr.text_detected
        else:
            c.text_like = low <= c.ink_fraction <= high
        c.page = _find_page(c)
    _blur(c)
    _exposure(c)
    _contrast(c)
    _resolution(c)
    _rotation(c)
    _skew(c)
    _glare(c)
    _cropping(c)
    _jpeg(c)
    issues = sorted(c.issues, key=lambda i: (-_RANK[i.severity], i.status != "detected"))
    return QualityResult(
        schema_version=SCHEMA_VERSION,
        status="ok",
        image_width=work.width,
        image_height=work.height,
        checks=tuple(c.checks),
        issues=tuple(issues),
        duration_ms=int((time.monotonic() - started) * 1000),
    )
