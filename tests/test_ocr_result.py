"""OCR result structure: assembly (layout.py), reading order, tiers, JSON schema v1.

No engine: results are built from hand-made engine words (mocked engine output).
"""

import json
from typing import Any

import pytest

from image_inspector.ocr.layout import (
    EngineBlock,
    EngineLine,
    EngineWord,
    ResultMeta,
    Tiers,
    build_result,
    order_blocks,
)
from image_inspector.ocr.normalize import NormalizationConfig
from image_inspector.ocr.result import (
    MAX_LINES,
    MAX_TOTAL_CHARS,
    MAX_UNREADABLE,
    Box,
    OcrResult,
    OcrResultError,
)
from image_inspector.workers.protocol import MAX_MESSAGE_BYTES

W, H = 1000, 800
META = ResultMeta(
    engine_version="5.3.4",
    languages="fas+eng|fas",
    image_width=W,
    image_height=H,
    orientation_degrees=0,
    orientation_source="osd",
    scale=1.0,
    duration_ms=12,
    skew_degrees=0.0,
    layout="lines",
)


def _identity(box: Box) -> Box:
    return box


def word(text: str, conf: float, box: Box) -> EngineWord:
    return EngineWord(text, conf, box)


def line(*words: EngineWord) -> EngineLine:
    return EngineLine(tuple(words))


def build(blocks: list[EngineBlock], **kwargs: Any) -> OcrResult:
    return build_result(blocks, META, _identity, Tiers(), NormalizationConfig(), **kwargs)


# ------------------------------------------------------------------ reading order


def test_rtl_page_reads_right_column_first() -> None:
    right = EngineBlock((line(word("ستون", 0.95, (600, 10, 700, 40))),))
    left = EngineBlock((line(word("دوم", 0.95, (100, 10, 200, 40))),))
    result = build([left, right])
    assert [ln.text_raw for ln in result.lines] == ["ستون", "دوم"]
    assert result.dominant_direction == "rtl"
    assert [b.index for b in result.blocks] == [0, 1]
    assert result.lines[0].block == 0


def test_ltr_page_reads_left_column_first() -> None:
    right = EngineBlock((line(word("second", 0.95, (600, 10, 700, 40))),))
    left = EngineBlock((line(word("first", 0.95, (100, 10, 200, 40))),))
    result = build([right, left])
    assert [ln.text_raw for ln in result.lines] == ["first", "second"]
    assert result.dominant_direction == "ltr"


def test_order_blocks_rows_then_columns() -> None:
    boxes: list[Box] = [(0, 300, 900, 340), (500, 0, 900, 200), (0, 0, 400, 200)]
    # A full-width row at the bottom, two columns above it.
    assert order_blocks(boxes, rtl=True) == [1, 2, 0]
    assert order_blocks(boxes, rtl=False) == [2, 1, 0]


def test_words_and_characters_are_never_reversed() -> None:
    words = (word("نسخه", 0.9, (500, 0, 600, 30)), word("Python", 0.9, (300, 0, 480, 30)))
    result = build([EngineBlock((line(*words),))])
    assert result.lines[0].text_raw == "نسخه Python"
    assert [w.text_raw for w in result.lines[0].words] == ["نسخه", "Python"]


# ------------------------------------------------------------------ tiers and regions


def test_tiers_confidence_and_unreadable_regions() -> None:
    blk = EngineBlock(
        (
            line(word("خوب", 0.95, (0, 0, 50, 30)), word("شاید", 0.70, (60, 0, 110, 30))),
            line(word("?!", 0.30, (0, 50, 50, 80))),
        )
    )
    result = build([blk])
    first, second = result.lines
    assert [w.tier for w in first.words] == ["confident", "low"]
    assert first.tier == "low"  # character-weighted mean 0.8 is below 0.85
    assert first.min_confidence == 0.70
    assert second.tier == "unreadable"
    assert [(u.box, u.reason) for u in result.unreadable] == [((0, 50, 50, 80), "low_confidence")]
    assert result.stats.unreadable_lines == 1
    assert result.stats.low_confidence_lines == 1


def test_unreadable_word_inside_readable_line_is_listed() -> None:
    blk = EngineBlock((line(word("خوب", 0.95, (0, 0, 50, 30)), word("x", 0.1, (60, 0, 70, 30))),))
    result = build([blk])
    assert [(u.box, u.reason) for u in result.unreadable] == [((60, 0, 70, 30), "low_confidence")]


def test_empty_and_control_words_become_empty_recognition() -> None:
    blk = EngineBlock((line(word("  ", 0.5, (0, 0, 10, 10)), word("a\x00", 0.9, (20, 0, 30, 10))),))
    result = build([blk])
    assert result.lines == ()
    assert not result.text_detected
    assert [u.reason for u in result.unreadable] == ["empty_recognition"] * 2


def test_not_recognised_regions_are_mapped_and_reported() -> None:
    def double(box: Box) -> Box:
        return (box[0] * 2, box[1] * 2, box[2] * 2, box[3] * 2)

    result = build_result(
        [], META, double, Tiers(), NormalizationConfig(), not_recognised=[(10, 10, 100, 30)]
    )
    assert not result.text_detected
    assert [(u.box, u.confidence, u.reason) for u in result.unreadable] == [
        ((20, 20, 200, 60), 0.0, "not_recognised")
    ]


def test_digits_normalised_in_text_norm_only() -> None:
    blk = EngineBlock((line(word("۱۴۰۳", 0.95, (0, 0, 80, 30))),))
    result = build([blk])
    ln = result.lines[0]
    assert (ln.text_raw, ln.text_norm, ln.applied_rules) == ("۱۴۰۳", "1403", ("N1",))
    assert ln.words[0].text_norm == "1403"
    assert ln.script == "digits"


# ------------------------------------------------------------------ limits


def test_line_limit_sets_truncated() -> None:
    lines = tuple(line(word("a", 0.9, (0, i, 10, i + 1))) for i in range(MAX_LINES + 5))
    result = build([EngineBlock(lines)])
    assert len(result.lines) == MAX_LINES
    assert result.truncated


def test_total_text_limit_sets_truncated() -> None:
    long = "x" * 900
    lines = tuple(line(word(long, 0.9, (0, i, 10, i + 1))) for i in range(30))
    result = build([EngineBlock(lines)])
    assert sum(len(ln.text_raw) for ln in result.lines) <= MAX_TOTAL_CHARS
    assert result.truncated


# ------------------------------------------------------------------ JSON schema


def sample() -> OcrResult:
    blk = EngineBlock(
        (
            line(word("نسخه", 0.95, (500, 0, 600, 30)), word("۱۲", 0.7, (400, 0, 450, 30))),
            line(word("x", 0.2, (0, 50, 20, 80))),
        )
    )
    return build([blk], not_recognised=[(0, 100, 300, 130)])


def test_json_round_trip_is_exact() -> None:
    result = sample()
    data = json.loads(json.dumps(result.to_json(), ensure_ascii=True))
    assert OcrResult.from_json(data) == result
    assert data["schema_version"] == 1
    assert data["layout"] == "lines"


def _mutations() -> list[tuple[str, Any]]:
    return [
        ("schema_version", 2),
        ("engine", "paddle"),
        ("orientation_degrees", 45),
        ("layout", "magic"),
        ("skew_degrees", 90.0),
        ("scale", 0.0),
        ("text_detected", 1),
        ("extra_key", True),
    ]


@pytest.mark.parametrize(("key", "value"), _mutations())
def test_from_json_rejects_invalid_top_level(key: str, value: Any) -> None:
    data = sample().to_json()
    data[key] = value
    with pytest.raises(OcrResultError):
        OcrResult.from_json(data)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["lines"][0].update(text_raw="a\nb"),  # control character
        lambda d: d["lines"][0].update(text_raw="x" * 1001),
        lambda d: d["lines"][0].update(box=[0, 0, W + 1, 10]),  # outside the image
        lambda d: d["lines"][0].update(box=[10, 0, 5, 10]),  # inverted
        lambda d: d["lines"][0].update(confidence=1.5),
        lambda d: d["lines"][0].update(tier="sure"),
        lambda d: d["lines"][0].update(applied_rules=["N9"]),
        lambda d: d["lines"][0].update(applied_rules=["N1", "N1"]),
        lambda d: d["lines"][0].update(index=5),
        lambda d: d["lines"][0].update(block=3),  # no such block
        lambda d: d["lines"][0]["words"][0].update(confidence="high"),
        lambda d: d["unreadable"][0].update(reason="guessed"),
        lambda d: d["blocks"][0].update(lines=[7]),
        lambda d: d["stats"].pop("line_count"),
        lambda d: d.update(engine_version="5.3.4-ünicode"),
    ],
)
def test_from_json_rejects_invalid_nested(mutate: Any) -> None:
    data = sample().to_json()
    mutate(data)
    with pytest.raises(OcrResultError):
        OcrResult.from_json(data)


def test_maximal_result_fits_in_a_protocol_message() -> None:
    """Worst legal case under the result limits stays below MAX_MESSAGE_BYTES."""
    # Many one-character Persian words (each escaped to 6 bytes in ASCII JSON) up to the
    # total-character limit, plus the maximum number of unreadable regions.
    per_line = 25  # 25 words * 2 chars ("ب" + space) = 50 chars per line
    lines = []
    for i in range(MAX_LINES):
        y = i * 2
        words = [word("ب", 0.7, (j * 40, y, j * 40 + 30, y + 2)) for j in range(per_line)]
        lines.append(line(*words))
    result = build_result(
        [EngineBlock(tuple(lines))],
        META,
        _identity,
        Tiers(),
        NormalizationConfig(),
        not_recognised=[(0, 0, 999, 799)] * MAX_UNREADABLE,
    )
    assert result.stats.word_count == MAX_LINES * per_line
    encoded = json.dumps(
        {"type": "RESULT", "ocr": result.to_json()}, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")
    assert len(encoded) < MAX_MESSAGE_BYTES
    assert len(encoded) > 1_000_000  # the case is genuinely large
