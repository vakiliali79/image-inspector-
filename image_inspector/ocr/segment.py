"""Own text-line segmentation: deskew, XY-cut into blocks, row projection into lines.

Why not Tesseract's page layout (PSM 3)? Measured in Phase 3: on clean Persian pages
it splits single text lines into several short "lines", drops lines or merges two,
erratically depending on the scale (for example a clean three-line page was correct at
scale 1.1 and 1.4 and fragmented at 1.0, 1.2, 1.3 and 1.5; the Ubuntu CLI build does
the same). Recognising one line at a time (PSM 7) with lines found here is stable, so
this is the primary path; Tesseract's layout remains the fallback for images this
simple analysis cannot segment (engine.py decides).

The analysis is for document-like images: dark text on a light background or the
reverse (Otsu), lines roughly horizontal after deskewing (within ``MAX_SKEW``).

Pure Pillow (no NumPy), on profiles computed by box-filter resizing.
"""

import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING, Final

from image_inspector.ocr.ink import ink_mask
from image_inspector.ocr.result import Box

if TYPE_CHECKING:
    from PIL import Image

MAX_SKEW: Final[float] = 6.0  # degrees searched by deskew()
_SKEW_STEP: Final[float] = 0.5
_SKEW_FINE: Final[float] = 0.1
_SKEW_WIDTH: Final[int] = 800  # deskew runs on a reduced copy
MIN_LINE_HEIGHT: Final[int] = 6  # pixels; smaller bands are specks or dots
MAX_LINES: Final[int] = 400  # the result's own limit (result.MAX_LINES)
# Above this ink fraction the image is not document-like (text pages measure about
# 5-15 %; Otsu keeps the minority class, so the maximum is 50 %, reached by noise).
MAX_INK_FRACTION: Final[float] = 0.30


@dataclass(frozen=True, slots=True)
class Segmentation:
    angle: float  # degrees, counter-clockwise rotation applied (PIL rotate convention)
    line_height: float  # median line-box height, pixels
    blocks: tuple[tuple[Box, ...], ...]  # line boxes per block, top to bottom


# ------------------------------------------------------------------ profiles


def _rows(mask: "Image.Image") -> list[int]:
    from PIL import Image

    return list(mask.resize((1, mask.height), Image.Resampling.BOX).tobytes())


def _cols(mask: "Image.Image") -> list[int]:
    from PIL import Image

    return list(mask.resize((mask.width, 1), Image.Resampling.BOX).tobytes())


def _runs(profile: Sequence[int]) -> list[tuple[int, int]]:
    """Maximal runs of non-zero values, as half-open intervals."""
    runs: list[tuple[int, int]] = []
    start = None
    for i, value in enumerate(profile):
        if value and start is None:
            start = i
        elif not value and start is not None:
            runs.append((start, i))
            start = None
    if start is not None:
        runs.append((start, len(profile)))
    return runs


def _gaps(profile: Sequence[int]) -> list[tuple[int, int]]:
    """Interior runs of zeros (not touching either end)."""
    runs = _runs(profile)
    return [(a[1], b[0]) for a, b in pairwise(runs)]


# ------------------------------------------------------------------ deskew


def _skew_score(mask: "Image.Image", angle: float) -> float:
    rows = _rows(mask.rotate(angle, fillcolor=0)) if angle else _rows(mask)
    return float(sum(v * v for v in rows))


def deskew_angle(mask: "Image.Image") -> float:
    """Rotation (degrees, PIL convention) that makes text rows horizontal; 0 if unsure."""
    from PIL import Image

    small = mask
    if mask.width > _SKEW_WIDTH:
        factor = _SKEW_WIDTH / mask.width
        small = mask.resize(
            (_SKEW_WIDTH, max(1, round(mask.height * factor))), Image.Resampling.BOX
        )
    steps = round(MAX_SKEW / _SKEW_STEP)
    coarse = [i * _SKEW_STEP for i in range(-steps, steps + 1)]
    scores = {a: _skew_score(small, a) for a in coarse}
    best = max(coarse, key=lambda a: (scores[a], -abs(a)))
    fine = [best + i * _SKEW_FINE for i in range(-4, 5)]
    for a in fine:
        if a not in scores:
            scores[a] = _skew_score(small, a)
    best = max(fine, key=lambda a: (scores[a], -abs(a)))
    # Below a quarter degree, rotating costs more (resampling blur) than it gains.
    return round(best, 2) if abs(best) >= 0.25 else 0.0


# ------------------------------------------------------------------ lines


def _line_bands(mask: "Image.Image") -> list[tuple[int, int]]:
    """Text-row bands of a region: ink runs; dots and diacritics merged into a line."""
    bands = [b for b in _runs(_rows(mask)) if b[1] - b[0] >= 2]
    if not bands:
        return []
    median = (
        statistics.median(b[1] - b[0] for b in bands if b[1] - b[0] >= MIN_LINE_HEIGHT)
        if any(b[1] - b[0] >= MIN_LINE_HEIGHT for b in bands)
        else max(b[1] - b[0] for b in bands)
    )
    # Merge thin bands (dots above/below Persian letters, underlines of diacritics)
    # into the nearest band within half a line height.
    changed = True
    while changed and len(bands) > 1:
        changed = False
        for i, (top, bottom) in enumerate(bands):
            if bottom - top >= 0.45 * median:
                continue
            gap_up = top - bands[i - 1][1] if i > 0 else None
            gap_down = bands[i + 1][0] - bottom if i + 1 < len(bands) else None
            options = [(g, j) for g, j in ((gap_up, i - 1), (gap_down, i + 1)) if g is not None]
            g, j = min(options)
            if g <= 0.5 * median:
                lo, hi = min(i, j), max(i, j)
                bands[lo : hi + 1] = [(bands[lo][0], bands[hi][1])]
                changed = True
                break
    bands = [b for b in bands if b[1] - b[0] >= max(MIN_LINE_HEIGHT, 0.3 * median)]
    if not bands:
        return []
    median = statistics.median(b[1] - b[0] for b in bands)
    # Split bands that are two lines touching (a descender meeting an ascender): cut at
    # the lightest row in the middle part.
    rows = _rows(mask)
    out: list[tuple[int, int]] = []
    for top, bottom in bands:
        out.extend(_split_tall(rows, top, bottom, median))
    return out


def _split_tall(rows: Sequence[int], top: int, bottom: int, median: float) -> list[tuple[int, int]]:
    if bottom - top <= 1.7 * median:
        return [(top, bottom)]
    lo, hi = top + round(0.6 * median), bottom - round(0.6 * median)
    if hi <= lo:
        return [(top, bottom)]
    cut = min(range(lo, hi), key=lambda r: rows[r])
    return _split_tall(rows, top, cut, median) + _split_tall(rows, cut, bottom, median)


# ------------------------------------------------------------------ blocks (XY-cut)


def _xy_cut(mask: "Image.Image", box: Box, line_height: float, depth: int = 0) -> list[Box]:
    """Leaf text regions of ``box`` (in ``mask`` coordinates), split at wide gaps."""
    x0, y0, x1, y1 = box
    region = mask.crop(box)
    rows, cols = _rows(region), _cols(region)
    row_runs, col_runs = _runs(rows), _runs(cols)
    if not row_runs or not col_runs:
        return []
    # Trim to the ink.
    tx0, tx1 = x0 + col_runs[0][0], x0 + col_runs[-1][1]
    ty0, ty1 = y0 + row_runs[0][0], y0 + row_runs[-1][1]
    if (tx0, ty0, tx1, ty1) != box:
        return _xy_cut(mask, (tx0, ty0, tx1, ty1), line_height, depth)
    if depth > 24:
        return [box]
    # Candidate cuts: a column gutter (>= 1.5 line heights) or a paragraph gap
    # (>= 1.2 line heights). The widest relative to its threshold wins.
    best: tuple[float, str, int, int] | None = None
    for a, b in _gaps(cols):
        score = (b - a) / (1.5 * line_height)
        if score >= 1.0 and (best is None or score > best[0]):
            best = (score, "v", a, b)
    for a, b in _gaps(rows):
        score = (b - a) / (1.2 * line_height)
        if score >= 1.0 and (best is None or score > best[0]):
            best = (score, "h", a, b)
    if best is None:
        return [box]
    _, kind, a, b = best
    cut = (a + b) // 2
    if kind == "v":
        parts = [(x0, y0, x0 + cut, y1), (x0 + cut, y0, x1, y1)]
    else:
        parts = [(x0, y0, x1, y0 + cut), (x0, y0 + cut, x1, y1)]
    return [leaf for part in parts for leaf in _xy_cut(mask, part, line_height, depth + 1)]


def _estimate_line_height(mask: "Image.Image") -> float:
    bands = [b[1] - b[0] for b in _runs(_rows(mask)) if b[1] - b[0] >= MIN_LINE_HEIGHT]
    return float(statistics.median(bands)) if bands else 0.0


def segment(gray: "Image.Image") -> tuple["Image.Image", Segmentation]:
    """Deskew ``gray`` and find its text lines. Returns the deskewed image too."""
    mask = _clean_mask(gray)
    if _ink_fraction(mask) > MAX_INK_FRACTION:
        return gray, Segmentation(0.0, 0.0, ())
    angle = deskew_angle(mask)
    if angle:
        gray = gray.rotate(angle, resample=_bicubic(), fillcolor=_background(gray, mask))
        mask = _clean_mask(gray)
    line_height = _estimate_line_height(mask)
    if line_height <= 0:
        return gray, Segmentation(angle, 0.0, ())
    blocks: list[tuple[Box, ...]] = []
    heights: list[int] = []
    total = 0
    for leaf in _xy_cut(mask, (0, 0, mask.width, mask.height), line_height):
        region = mask.crop(leaf)
        lines: list[Box] = []
        for top, bottom in _line_bands(region):
            strip = region.crop((0, top, region.width, bottom))
            runs = _runs(_cols(strip))
            if not runs:
                continue
            lines.append(
                (leaf[0] + runs[0][0], leaf[1] + top, leaf[0] + runs[-1][1], leaf[1] + bottom)
            )
            heights.append(bottom - top)
        lines = lines[: MAX_LINES - total]
        total += len(lines)
        if lines:
            blocks.append(tuple(lines))
        if total >= MAX_LINES:
            break
    median = float(statistics.median(heights)) if heights else 0.0
    return gray, Segmentation(angle, median, tuple(blocks))


def _ink_fraction(mask: "Image.Image") -> float:
    from PIL import ImageStat

    return float(ImageStat.Stat(mask).mean[0]) / 255.0


def _clean_mask(gray: "Image.Image") -> "Image.Image":
    """Ink mask without isolated specks (3x3 median): noise must not join text rows."""
    from PIL import ImageFilter

    return ink_mask(gray).filter(ImageFilter.MedianFilter(3))


def _bicubic() -> "Image.Resampling":
    from PIL import Image

    return Image.Resampling.BICUBIC


def _background(gray: "Image.Image", mask: "Image.Image") -> int:
    """Fill value for areas uncovered by rotation: the background (non-ink) level."""
    from PIL import ImageStat

    inverted = mask.point(lambda v: 255 - v)
    stat = ImageStat.Stat(gray, mask=inverted)
    return round(stat.mean[0]) if stat.count[0] else 255
