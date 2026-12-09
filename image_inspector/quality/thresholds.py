"""All quality thresholds in one place (ARCHITECTURE §7). Values and their basis:
``docs/phases/PHASE_4.md`` §4.

They were set on the synthetic degradation set (``tools/quality_bench``), whose
parameters are known; they are **not** calibrated on real photographs (Phase 7). Each
severity table lists the lower bounds of ``low``, ``medium``, ``high``, ``critical``
for metrics where larger is worse, or the upper bounds where smaller is worse.
"""

from typing import Final

# ------------------------------------------------------------------ content
BLANK_MAX_STRUCTURE: Final[int] = 8  # p99 - p1 on a 128 px copy (metrics.structure_spread)
BLANK_DARK_MEAN: Final[float] = 40.0  # a blank image this dark is also underexposed

# ------------------------------------------------------------------ blur (re-blur ratio)
BLUR_SEVERITY: Final[tuple[float, float, float, float]] = (0.45, 0.60, 0.72, 0.84)
BLUR_DETECTED_MARGIN: Final[float] = 0.10  # above the low bound: no corroboration needed
TEXT_BLUR_LINE_HEIGHT: Final[float] = 32.0  # text regions are measured at this line height

# ------------------------------------------------------------------ exposure (0-255)
UNDER_MAX_MEAN: Final[float] = 90.0
UNDER_P99: Final[tuple[int, int, int, int]] = (150, 115, 80, 45)  # smaller is worse
OVER_MIN_MEAN: Final[float] = 170.0
OVER_P1: Final[tuple[int, int, int, int]] = (135, 165, 195, 225)  # larger is worse
OVER_MIN_P99: Final[int] = 245  # overexposure clips the highlights; a pale image alone is not

# ------------------------------------------------------------------ contrast
CONTRAST_SPREAD: Final[tuple[int, int, int, int]] = (110, 80, 50, 25)  # p99 - p1, smaller worse

# ------------------------------------------------------------------ resolution (original px)
SHORT_SIDE: Final[tuple[int, int, int, int]] = (720, 480, 320, 200)  # smaller is worse
TEXT_LINE_HEIGHT: Final[tuple[float, float, float, float]] = (12.0, 10.0, 8.0, 6.0)

# ------------------------------------------------------------------ rotation
ROTATION_MIN_OCR_CONF: Final[float] = 0.60  # OCR mean confidence after rotating (tier bound)

# ------------------------------------------------------------------ skew (degrees)
SKEW_MAX_ANGLE: Final[float] = 20.0  # search range, +-
SKEW_SEVERITY: Final[tuple[float, float, float, float]] = (1.5, 3.0, 7.0, 15.0)
SKEW_MIN_PEAK: Final[float] = 0.15  # below: the profile has no clear best angle
SKEW_DETECTED_PEAK: Final[float] = 0.35
TEXT_LIKE_INK: Final[tuple[float, float]] = (0.002, 0.25)  # local-ink share (metrics)

# ------------------------------------------------------------------ glare
GLARE_MIN_VALUE: Final[int] = 250  # HSV value
GLARE_MAX_SATURATION: Final[int] = 40
GLARE_MAX_BACKGROUND: Final[int] = 242  # page median above this: glare not separable
GLARE_GRID_CELLS: Final[int] = 200  # cells along the longer side
GLARE_MIN_AREA: Final[float] = 0.002  # fraction of the image, per component
GLARE_AREA: Final[tuple[float, float, float, float]] = (0.002, 0.01, 0.04, 0.15)
GLARE_DETECTED_MARGIN: Final[int] = 30  # GLARE_MIN_VALUE - background median

# ------------------------------------------------------------------ cropping
EDGE_MARGIN_FRACTION: Final[float] = 0.004  # of the shorter side, at least 2 px
EDGE_INK_FRACTION: Final[float] = 0.08  # ink in the edge strip next to a word
PAGE_MAX_SIDE: Final[int] = 256  # page detection runs on this small copy
PAGE_FRACTION: Final[tuple[float, float]] = (0.15, 0.97)  # bright (page) share
PAGE_MIN_CONTRAST: Final[float] = 40.0  # page mean - surround mean
PAGE_MIN_FILL: Final[float] = 0.65  # page area / its bounding box (a 12-degree tilt: ~0.7)
PAGE_SIDE_TOUCH: Final[float] = 0.20  # share of a border that the page covers
PAGE_MIN_SURROUND: Final[float] = 0.25  # share of all border pixels that are surround

# ------------------------------------------------------------------ JPEG (IJG quality)
JPEG_QUALITY: Final[tuple[int, int, int, int]] = (65, 50, 30, 15)  # smaller is worse

SEVERITIES: Final[tuple[str, str, str, str]] = ("low", "medium", "high", "critical")


def severity_larger_worse(value: float, bounds: tuple[float, float, float, float]) -> str | None:
    level = None
    for name, bound in zip(SEVERITIES, bounds, strict=True):
        if value >= bound:
            level = name
    return level


def severity_smaller_worse(value: float, bounds: tuple[float, float, float, float]) -> str | None:
    level = None
    for name, bound in zip(SEVERITIES, bounds, strict=True):
        if value < bound:
            level = name
    return level
