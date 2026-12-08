"""Build OcrResult values for tests from hand-made engine words (no engine)."""

from collections.abc import Sequence

from image_inspector.ocr.layout import (
    EngineBlock,
    EngineLine,
    EngineWord,
    ResultMeta,
    Tiers,
    build_result,
)
from image_inspector.ocr.normalize import NormalizationConfig
from image_inspector.ocr.result import Box, OcrResult

WordSpec = tuple[str, float]  # (text, confidence 0-1)


def make_result(
    lines: Sequence[Sequence[WordSpec]],
    *,
    width: int = 1000,
    orientation: int = 0,
    not_recognised: Sequence[Box] = (),
    disputed: frozenset[str] = frozenset(),
) -> OcrResult:
    """One block; lines top to bottom; words laid out right to left, 40 px apart."""
    engine_lines = []
    for i, words in enumerate(lines):
        y = 10 + i * 40
        engine_lines.append(
            EngineLine(
                tuple(
                    EngineWord(
                        text,
                        conf,
                        (width - 60 * (j + 1), y, width - 60 * j - 10, y + 30),
                        disputed=text in disputed,
                    )
                    for j, (text, conf) in enumerate(words)
                )
            )
        )
    height = 20 + 40 * max(1, len(lines))
    meta = ResultMeta(
        engine_version="5.3.4", languages="fas+eng|fas", image_width=width,
        image_height=height, orientation_degrees=orientation, orientation_source="osd",
        scale=1.0, duration_ms=42, skew_degrees=0.0, layout="lines",
    )  # fmt: skip
    blocks = [EngineBlock(tuple(engine_lines))] if engine_lines else []
    return build_result(
        blocks, meta, lambda b: b, Tiers(), NormalizationConfig(), not_recognised=not_recognised
    )
