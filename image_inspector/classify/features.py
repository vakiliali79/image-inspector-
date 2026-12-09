"""Image and text-layout features for the rules classifier. Pure Pillow, deterministic.

Every feature is a plain number (``Features``). Pixel features use a working copy of at
most ``WORK_SIDE`` px, except the flat-colour and palette measurements, which need the
original pixel values and use a central crop of at most ``CROP_SIDE`` px at full
resolution (downscaling would average photo noise into artificial flat areas). Nothing
here keeps pixels or text after it returns.
"""

import statistics
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Final

import image_inspector.quality.metrics as qm
from image_inspector.classify import lexicon

if TYPE_CHECKING:
    from PIL import Image

    from image_inspector.ocr.result import OcrResult

WORK_SIDE: Final[int] = 800
CROP_SIDE: Final[int] = 1024
SATURATED: Final[int] = 90  # HSV saturation of a "coloured" pixel
LINE_COVERAGE: Final[float] = 0.4  # share of the width/height a ruled line spans
MAX_PALETTE: Final[int] = 8192
# An OCR "line" taller than this share of the image is a segmentation failure (seen on
# bordered certificates), not a text line: it counts as unreadable, not as a text line.
MAX_LINE_SHARE: Final[float] = 0.2


@dataclass(frozen=True, slots=True)
class Features:
    aspect: float  # width / height
    colour_share: float  # pixels with saturation >= SATURATED (and not dark)
    saturation: float  # mean saturation 0-1
    flat_share: float  # pixels whose 3x3 neighbourhood is exactly uniform
    palette: float  # distinct colours in the central crop (capped)
    edge_share: float  # pixels on strong edges
    ink_share: float  # local-contrast ink (quality.metrics.ink_fraction)
    ink_rows: float  # coefficient of variation of the ink row profile (text rows > ~1)
    h_lines: float  # ruled horizontal lines
    v_lines: float  # ruled vertical lines
    axes: float  # 1 when a left vertical and a bottom horizontal line meet (chart axes)
    lines: float  # readable OCR lines
    text_area: float  # OCR line boxes / image area
    ocr_confidence: float  # OCR mean confidence (0 when no text)
    unrecognised: float  # unreadable lines + not-recognised regions, share of all
    unread_regions: float  # count of unreadable lines + not-recognised regions
    line_height_cv: float  # variation of OCR line heights (0 when < 2 lines)
    headline: float  # tallest OCR line / image height
    short_lines: float  # share of lines with <= 3 words
    invoice_hits: float
    document_hits: float
    amounts: float

    def as_dict(self) -> dict[str, float]:
        return {k: round(float(v), 4) for k, v in asdict(self).items()}


def extract(image: "Image.Image", ocr: "OcrResult | None") -> Features:
    pixel = _pixel_features(image)
    text = _text_features(ocr, image.width, image.height)
    return Features(aspect=image.width / max(1, image.height), **pixel, **text)


def _pixel_features(image: "Image.Image") -> dict[str, float]:
    from PIL import Image as PILImage
    from PIL import ImageChops, ImageFilter, ImageStat

    rgb = image if image.mode == "RGB" else image.convert("RGB")
    scale = min(1.0, WORK_SIDE / max(rgb.size))
    size = (max(1, round(rgb.width * scale)), max(1, round(rgb.height * scale)))
    work = rgb.resize(size, PILImage.Resampling.BOX) if scale < 1.0 else rgb
    _, sat, val = work.convert("HSV").split()
    coloured = ImageChops.multiply(qm.threshold_mask(sat, SATURATED), qm.threshold_mask(val, 60))
    gray = work.convert("L")
    edges = gray.filter(ImageFilter.FIND_EDGES).point(lambda v: 255 if v >= 48 else 0)

    # Exact flat areas and palette on a full-resolution central crop.
    cw, ch = min(CROP_SIDE, rgb.width), min(CROP_SIDE, rgb.height)
    left, top = (rgb.width - cw) // 2, (rgb.height - ch) // 2
    crop = rgb.crop((left, top, left + cw, top + ch))
    crop_gray = crop.convert("L")
    if min(crop.size) >= 3:
        spread = ImageChops.subtract(
            crop_gray.filter(ImageFilter.MaxFilter(3)), crop_gray.filter(ImageFilter.MinFilter(3))
        )
        flat = _share(spread.point(lambda v: 255 if v == 0 else 0))
    else:
        flat = 1.0
    colours = crop.getcolors(MAX_PALETTE)
    palette = float(len(colours)) if colours is not None else float(MAX_PALETTE + 1)

    mask, ink = qm.ink_fraction(gray)
    rows = list(mask.resize((1, mask.height), PILImage.Resampling.BOX).tobytes())
    mean_row = statistics.fmean(rows) if rows else 0.0
    ink_rows = statistics.pstdev(rows) / mean_row if mean_row > 0 else 0.0
    h_lines, bottom_line = _ruled(mask, horizontal=True)
    v_lines, left_line = _ruled(mask, horizontal=False)
    return {
        "colour_share": _share(coloured),
        "saturation": ImageStat.Stat(sat).mean[0] / 255.0,
        "flat_share": flat,
        "palette": palette,
        "edge_share": _share(edges),
        "ink_share": ink,
        "ink_rows": ink_rows,
        "h_lines": float(h_lines),
        "v_lines": float(v_lines),
        "axes": 1.0 if bottom_line and left_line else 0.0,
    }


def _share(mask: "Image.Image") -> float:
    from PIL import ImageStat

    return ImageStat.Stat(mask).mean[0] / 255.0


def _ruled(mask: "Image.Image", *, horizontal: bool) -> tuple[int, bool]:
    """Count ruled lines (runs of rows/columns mostly covered by ink) and report whether
    one lies in the bottom (horizontal) or left (vertical) third, as chart axes do."""
    from PIL import Image as PILImage

    if horizontal:
        profile = mask.resize((1, mask.height), PILImage.Resampling.BOX).tobytes()
    else:
        profile = mask.resize((mask.width, 1), PILImage.Resampling.BOX).tobytes()
    level = 255 * LINE_COVERAGE
    count, inside, edge_line = 0, False, False
    n = len(profile)
    for i, v in enumerate(profile):
        on = v >= level
        if on and not inside:
            count += 1
            third = i >= 2 * n / 3 if horizontal else i <= n / 3
            edge_line = edge_line or third
        inside = on
    return count, edge_line


def _text_features(ocr: "OcrResult | None", width: int, height: int) -> dict[str, float]:
    empty = {
        "lines": 0.0,
        "text_area": 0.0,
        "ocr_confidence": 0.0,
        "unrecognised": 0.0,
        "unread_regions": 0.0,
        "line_height_cv": 0.0,
        "headline": 0.0,
        "short_lines": 0.0,
        "invoice_hits": 0.0,
        "document_hits": 0.0,
        "amounts": 0.0,
    }
    if ocr is None:
        return empty
    plausible = [line for line in ocr.lines if line.box[3] - line.box[1] <= MAX_LINE_SHARE * height]
    readable = [line for line in plausible if line.tier != "unreadable"]
    bad = (len(ocr.lines) - len(readable)) + sum(
        1 for u in ocr.unreadable if u.reason == "not_recognised"
    )
    total = len(readable) + bad
    unrecognised = bad / total if total else 0.0
    if not readable:
        return empty | {"unrecognised": unrecognised, "unread_regions": float(bad)}
    area = max(1, width * height)
    heights = [max(1, line.box[3] - line.box[1]) for line in readable]
    cv = statistics.pstdev(heights) / statistics.fmean(heights) if len(heights) >= 2 else 0.0
    text = "\n".join(line.text_norm for line in readable)
    return {
        "lines": float(len(readable)),
        "text_area": min(
            1.0,
            sum((b[2] - b[0]) * (b[3] - b[1]) for b in (line.box for line in readable)) / area,
        ),
        "ocr_confidence": ocr.stats.mean_confidence,
        "unrecognised": unrecognised,
        "unread_regions": float(bad),
        "line_height_cv": cv,
        "headline": max(heights) / max(1, height),
        "short_lines": sum(1 for line in readable if len(line.words) <= 3) / len(readable),
        "invoice_hits": float(lexicon.invoice_hits(text)),
        "document_hits": float(lexicon.document_hits(text)),
        "amounts": float(lexicon.amounts(text)),
    }
