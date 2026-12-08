"""Detect text that the engine may have missed: ink not covered by any recognised word.

Tesseract's line finding occasionally drops a whole text line or merges two lines
(measured in Phase 3: a few lines per 192, at scale-dependent positions). Dropping text
silently is the worst outcome for this product, so after recognition we look for
line-shaped bands of dark pixels that no word box covers. The engine retries at another
scale when it finds some, and reports what remains as ``not_recognised`` unreadable
regions instead of omitting it.

Pure Pillow (no NumPy): Otsu threshold from the histogram, row and column profiles by
box-filter resizing.
"""

from collections.abc import Sequence
from typing import TYPE_CHECKING

from image_inspector.ocr.result import Box

if TYPE_CHECKING:
    from PIL import Image


def otsu_threshold(histogram: Sequence[int]) -> int:
    total = sum(histogram)
    if total == 0:
        return 127
    sum_all = sum(i * h for i, h in enumerate(histogram))
    weight_bg = 0
    sum_bg = 0.0
    best_t, best_var = 127, -1.0
    for t, h in enumerate(histogram):
        weight_bg += h
        if weight_bg == 0:
            continue
        weight_fg = total - weight_bg
        if weight_fg == 0:
            break
        sum_bg += t * h
        mean_bg = sum_bg / weight_bg
        mean_fg = (sum_all - sum_bg) / weight_fg
        between = weight_bg * weight_fg * (mean_bg - mean_fg) ** 2
        if between > best_var:
            best_var, best_t = between, t
    return best_t


def ink_mask(gray: "Image.Image") -> "Image.Image":
    """255 where there is ink (the minority class after Otsu), else 0."""
    from PIL import ImageStat

    t = otsu_threshold(gray.histogram())
    mask = gray.point(lambda v: 255 if v <= t else 0)
    if ImageStat.Stat(mask).mean[0] > 127:  # light text on a dark background
        mask = mask.point(lambda v: 255 - v)
    return mask


def _runs(profile: Sequence[int], threshold: float, max_gap: int) -> list[tuple[int, int]]:
    runs: list[tuple[int, int]] = []
    start = None
    last = -(10**9)
    for i, value in enumerate(profile):
        if value > threshold:
            if start is None:
                start = i
            elif i - last > max_gap + 1:
                runs.append((start, last + 1))
                start = i
            last = i
    if start is not None:
        runs.append((start, last + 1))
    return runs


def uncovered_bands(
    gray: "Image.Image", word_boxes: Sequence[Box], line_height: float
) -> list[Box]:
    """Line-shaped ink bands not covered by any word box (in ``gray``'s coordinates)."""
    from PIL import Image, ImageDraw

    if line_height <= 0:
        return []
    mask = ink_mask(gray)
    pad = max(1, round(0.25 * line_height))
    draw = ImageDraw.Draw(mask)
    for x0, y0, x1, y1 in word_boxes:
        draw.rectangle((x0 - pad, y0 - pad, x1 + pad, y1 + pad), fill=0)
    width, height = mask.size
    rows = list(mask.resize((1, height), Image.Resampling.BOX).tobytes())
    # A text row has ink over at least half a line height of its width.
    row_threshold = 255 * min(1.0, 0.5 * line_height / width)
    bands: list[Box] = []
    for top, bottom in _runs(rows, row_threshold, max(1, round(0.2 * line_height))):
        band_h = bottom - top
        if not 0.4 * line_height <= band_h <= 2.5 * line_height:
            continue
        strip = mask.crop((0, top, width, bottom))
        cols = list(strip.resize((width, 1), Image.Resampling.BOX).tobytes())
        for left, right in _runs(cols, 255 * 0.05, max(1, round(1.5 * line_height))):
            if right - left >= line_height:
                bands.append((left, top, right, bottom))
    return bands
