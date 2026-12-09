"""Measurements for the quality checks. Pure Pillow (no NumPy/OpenCV), deterministic.

Every function takes Pillow images and returns plain numbers; none keeps or logs pixel
data. Coordinates are in the working copy unless stated otherwise.
"""

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from image_inspector.ocr.ink import ink_mask, otsu_threshold

if TYPE_CHECKING:
    from PIL import Image

WORK_MAX_SIDE: Final[int] = 1600  # working copy for global metrics
SKEW_WIDTH: Final[int] = 640  # the skew search runs on a reduced ink mask
REBLUR_RADIUS: Final[int] = 4  # 9-tap box (Crete-Roffet et al. 2007)


@dataclass(frozen=True, slots=True)
class Work:
    """Grayscale and colour working copies of the user's (EXIF-corrected) image."""

    gray: "Image.Image"
    rgb: "Image.Image"
    scale: float  # working-copy pixels per original pixel (<= 1)
    width: int  # original size
    height: int


def working_copy(image: "Image.Image", max_side: int = WORK_MAX_SIDE) -> Work:
    from PIL import Image

    rgb = image if image.mode == "RGB" else image.convert("RGB")
    width, height = rgb.size
    scale = min(1.0, max_side / max(width, height))
    if scale < 1.0:
        size = (max(1, round(width * scale)), max(1, round(height * scale)))
        small = rgb.resize(size, Image.Resampling.BOX)
    else:
        small = rgb.copy()
    return Work(small.convert("L"), small, scale, width, height)


# ------------------------------------------------------------------ luminance


@dataclass(frozen=True, slots=True)
class Luminance:
    mean: float
    std: float
    p1: int
    p5: int
    p50: int
    p95: int
    p99: int
    clip_low: float  # fraction of pixels <= 2
    clip_high: float  # fraction of pixels >= 253


def percentile(histogram: Sequence[int], fraction: float) -> int:
    total = sum(histogram)
    if total == 0:
        return 0
    target = fraction * total
    running = 0
    for value, count in enumerate(histogram):
        running += count
        if running >= target and count:
            return value
    return len(histogram) - 1


def luminance(gray: "Image.Image") -> Luminance:
    from PIL import ImageStat

    hist = gray.histogram()
    total = max(1, sum(hist))
    stat = ImageStat.Stat(gray)
    return Luminance(
        mean=stat.mean[0],
        std=stat.stddev[0],
        p1=percentile(hist, 0.01),
        p5=percentile(hist, 0.05),
        p50=percentile(hist, 0.50),
        p95=percentile(hist, 0.95),
        p99=percentile(hist, 0.99),
        clip_low=sum(hist[:3]) / total,
        clip_high=sum(hist[253:]) / total,
    )


# ------------------------------------------------------------------ sharpness


def _diff_sum(image: "Image.Image", horizontal: bool) -> float:
    """Sum of absolute differences between neighbouring pixels along one axis."""
    from PIL import ImageChops, ImageStat

    w, h = image.size
    if horizontal:
        a, b = image.crop((1, 0, w, h)), image.crop((0, 0, w - 1, h))
    else:
        a, b = image.crop((0, 1, w, h)), image.crop((0, 0, w, h - 1))
    return float(ImageStat.Stat(ImageChops.difference(a, b)).sum[0])


def _lost_sum(image: "Image.Image", blurred: "Image.Image", horizontal: bool) -> float:
    """Sum of max(0, D_F - D_B): neighbour-difference energy that the re-blur removed."""
    from PIL import ImageChops, ImageStat

    w, h = image.size
    if horizontal:
        crop_a, crop_b = (1, 0, w, h), (0, 0, w - 1, h)
    else:
        crop_a, crop_b = (0, 1, w, h), (0, 0, w, h - 1)
    d_f = ImageChops.difference(image.crop(crop_a), image.crop(crop_b))
    d_b = ImageChops.difference(blurred.crop(crop_a), blurred.crop(crop_b))
    return float(ImageStat.Stat(ImageChops.subtract(d_f, d_b)).sum[0])


@dataclass(frozen=True, slots=True)
class Sharpness:
    blur: float  # 0 (sharp) .. 1 (no fine detail left); max of the two axes
    detail: float  # mean absolute neighbour difference (grey levels per pixel)


def reblur(gray: "Image.Image") -> Sharpness:
    """No-reference blur estimate (Crete-Roffet, Dolmiere, Ladret, Nicolas, 2007).

    The image is blurred again with a 9-tap box along one axis. A sharp image loses much
    of its neighbour-difference energy; an already blurred one loses little. Per axis:
    ``blur = (sum D_F - sum max(0, D_F - D_B)) / sum D_F``; the result is the larger.
    """
    from PIL import ImageFilter

    w, h = gray.size
    if w < 3 or h < 3:
        return Sharpness(1.0, 0.0)
    values: list[float] = []
    total = 0.0
    for horizontal in (True, False):
        radius = (REBLUR_RADIUS, 0) if horizontal else (0, REBLUR_RADIUS)
        blurred = gray.filter(ImageFilter.BoxBlur(radius))
        s_f = _diff_sum(gray, horizontal)
        total += s_f
        if s_f <= 0:
            values.append(1.0)
            continue
        values.append(max(0.0, (s_f - _lost_sum(gray, blurred, horizontal)) / s_f))
    return Sharpness(blur=max(values), detail=total / (2 * w * h))


# ------------------------------------------------------------------ skew


def _row_energy(mask: "Image.Image", angle: float) -> float:
    from PIL import Image

    rotated = mask.rotate(angle, resample=Image.Resampling.BILINEAR, fillcolor=0) if angle else mask
    rows = rotated.resize((1, rotated.height), Image.Resampling.BOX).tobytes()
    return float(sum(v * v for v in rows))


@dataclass(frozen=True, slots=True)
class Skew:
    angle: float  # degrees; the text's tilt, counter-clockwise positive
    peak: float  # 0..1: how much the best angle stands out from the others


def skew_search(mask: "Image.Image", max_angle: float, step: float = 0.5) -> Skew:
    """Projection-profile skew search on an ink mask (text rows give sharp profiles)."""
    from PIL import Image

    small = mask
    if mask.width > SKEW_WIDTH:
        factor = SKEW_WIDTH / mask.width
        small = mask.resize((SKEW_WIDTH, max(1, round(mask.height * factor))), Image.Resampling.BOX)
    steps = round(max_angle / step)
    coarse = [i * step for i in range(-steps, steps + 1)]
    scores = {a: _row_energy(small, a) for a in coarse}
    best = max(coarse, key=lambda a: (scores[a], -abs(a)))
    ordered = sorted(scores.values())
    median = ordered[len(ordered) // 2]
    peak = (scores[best] - median) / scores[best] if scores[best] > 0 else 0.0
    for a in (best + i * 0.1 for i in range(-4, 5)):
        a = round(a, 2)
        if a not in scores:
            scores[a] = _row_energy(small, a)
    best = max((a for a in scores if abs(a - best) <= 0.45), key=lambda a: (scores[a], -abs(a)))
    # mask.rotate(best) makes rows horizontal, so the text itself is tilted by -best.
    return Skew(angle=round(-best, 1) + 0.0, peak=round(peak, 4))


# ------------------------------------------------------------------ masks and components


INK_RADIUS: Final[int] = 12  # neighbourhood for the local ink threshold (working copy)
INK_DELTA: Final[int] = 20  # ink is this much darker than its neighbourhood
STRUCTURE_SIDE: Final[int] = 128  # copy size for the blank-image test


def ink_fraction(gray: "Image.Image") -> tuple["Image.Image", float]:
    """Local ink mask (255 = ink) and its share of the image.

    A pixel is ink when it is at least ``INK_DELTA`` darker than the mean of its
    neighbourhood. Unlike a global Otsu split, a dark table around a light page, a shadow
    or an underexposed photo is not counted as ink; only small dark marks are.
    """
    from PIL import ImageChops, ImageFilter, ImageStat

    local = gray.filter(ImageFilter.BoxBlur(INK_RADIUS))
    mask = ImageChops.subtract(local, gray).point(lambda v: 255 if v >= INK_DELTA else 0)
    return mask, ImageStat.Stat(mask).mean[0] / 255.0


def global_ink_fraction(gray: "Image.Image") -> float:
    """Share of the Otsu minority class (the Phase 3 ink mask), for comparison only."""
    from PIL import ImageStat

    return ImageStat.Stat(ink_mask(gray)).mean[0] / 255.0


def structure_spread(gray: "Image.Image") -> int:
    """p99 - p1 on a ``STRUCTURE_SIDE`` copy: sensor noise averages out, content does not."""
    from PIL import Image

    factor = min(1.0, STRUCTURE_SIDE / max(gray.size))
    size = (max(1, round(gray.width * factor)), max(1, round(gray.height * factor)))
    hist = gray.resize(size, Image.Resampling.BOX).histogram()
    return percentile(hist, 0.99) - percentile(hist, 0.01)


def threshold_mask(gray: "Image.Image", low: int, high: int = 255) -> "Image.Image":
    """255 where low <= value <= high."""
    return gray.point(lambda v: 255 if low <= v <= high else 0)


def components(grid: "Image.Image", min_cells: int) -> list[tuple[int, tuple[int, int, int, int]]]:
    """4-connected components of non-zero cells: ``(cell count, (x0, y0, x1, y1))``."""
    w, h = grid.size
    data = grid.tobytes()
    seen = bytearray(w * h)
    found: list[tuple[int, tuple[int, int, int, int]]] = []
    for start in range(w * h):
        if not data[start] or seen[start]:
            continue
        seen[start] = 1
        queue = deque([start])
        count, x0, y0, x1, y1 = 0, w, h, 0, 0
        while queue:
            i = queue.popleft()
            count += 1
            x, y = i % w, i // w
            x0, y0, x1, y1 = min(x0, x), min(y0, y), max(x1, x + 1), max(y1, y + 1)
            for j in (i - 1 if x else -1, i + 1 if x + 1 < w else -1, i - w, i + w):
                if 0 <= j < w * h and data[j] and not seen[j]:
                    seen[j] = 1
                    queue.append(j)
        if count >= min_cells:
            found.append((count, (x0, y0, x1, y1)))
    return sorted(found, key=lambda c: -c[0])


def to_grid(mask: "Image.Image", cell: int, fill: float = 0.5) -> "Image.Image":
    """Reduce a 0/255 mask to cells of ``cell`` px; a cell is on when >= ``fill`` is on."""
    from PIL import Image

    w, h = mask.size
    size = (max(1, w // cell), max(1, h // cell))
    level = round(255 * fill)
    return mask.resize(size, Image.Resampling.BOX).point(lambda v: 255 if v >= level else 0)


def otsu(gray: "Image.Image") -> int:
    return otsu_threshold(gray.histogram())
