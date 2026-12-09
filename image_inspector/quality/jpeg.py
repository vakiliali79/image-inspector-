"""Estimate the JPEG quality setting from the file's luminance quantisation table.

The IJG libjpeg encoder (used by Pillow, most software and many cameras' firmware)
scales the standard luminance table (ITU-T T.81 Annex K, Table K.1) by
``scale = 5000 // q`` for q < 50 and ``200 - 2q`` otherwise, then
``max(1, min(255, (t * scale + 50) // 100))``. The estimate is the q whose table is
closest; ``exact`` says the table matches an IJG table exactly. Encoders with their own
tables get the nearest IJG-equivalent quality, which is an approximation.

This is a fact about the file's compression settings, not about its content. A file
re-saved at high quality after an earlier low-quality save keeps the earlier
artifacts but reports the later, higher setting.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

_STD_LUMINANCE: Final[tuple[int, ...]] = (
    16, 11, 10, 16, 24, 40, 51, 61,
    12, 12, 14, 19, 26, 58, 60, 55,
    14, 13, 16, 24, 40, 57, 69, 56,
    14, 17, 22, 29, 51, 87, 80, 62,
    18, 22, 37, 56, 68, 109, 103, 77,
    24, 35, 55, 64, 81, 104, 113, 92,
    49, 64, 78, 87, 103, 121, 120, 101,
    72, 92, 95, 98, 112, 100, 103, 99,
)  # fmt: skip


def ijg_table(quality: int) -> tuple[int, ...]:
    scale = 5000 // quality if quality < 50 else 200 - 2 * quality
    return tuple(max(1, min(255, (t * scale + 50) // 100)) for t in _STD_LUMINANCE)


_TABLES: Final[dict[int, tuple[int, ...]]] = {q: ijg_table(q) for q in range(1, 101)}


@dataclass(frozen=True, slots=True)
class JpegQuality:
    quality: int  # 1..100, IJG scale
    exact: bool


def estimate(tables: Mapping[int, Sequence[int]]) -> JpegQuality | None:
    """From Pillow's ``Image.quantization`` (table 0 = luminance, natural order)."""
    luma = tables.get(0)
    if luma is None or len(luma) != 64 or any(not 1 <= int(v) <= 65535 for v in luma):
        return None
    values = [int(v) for v in luma]

    def distance(q: int) -> int:
        return sum(abs(a - b) for a, b in zip(values, _TABLES[q], strict=True))

    best = min(range(1, 101), key=lambda q: (distance(q), -q))
    return JpegQuality(best, distance(best) == 0)
