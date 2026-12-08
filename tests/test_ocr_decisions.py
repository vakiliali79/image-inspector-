"""Owner decisions closing Phase 3 (PHASE_3.md §9): tiers, N2-N5, disputed digits.

No engine: results are built from hand-made engine words (mocked engine output).
"""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from image_inspector.config import Settings
from image_inspector.ocr.engine import mark_disputed
from image_inspector.ocr.layout import (
    EngineBlock,
    EngineLine,
    EngineWord,
    ResultMeta,
    Tiers,
    build_result,
)
from image_inspector.ocr.normalize import NormalizationConfig
from image_inspector.ocr.result import Box, OcrResult, OcrResultError
from image_inspector.pipeline.ocr_pipeline import config_from_options

LRM, RLM, ALM = chr(0x200E), chr(0x200F), chr(0x061C)
META = ResultMeta(
    engine_version="5.3.4", languages="fas+eng|fas", image_width=1000, image_height=400,
    orientation_degrees=0, orientation_source="osd", scale=1.0, duration_ms=1,
    skew_degrees=0.0, layout="lines",
)  # fmt: skip
PATHS = {"tesseract_lib": "/x/lib.so", "tessdata_dir": "/x"}


def _identity(box: Box) -> Box:
    return box


def build(
    words: list[tuple[str, float, bool]],
    norm: NormalizationConfig | None = None,
    tiers: Tiers | None = None,
) -> OcrResult:
    """One line; words laid out right to left."""
    engine_words = tuple(
        EngineWord(text, conf, (900 - 100 * i, 10, 980 - 100 * i, 40), disputed=disputed)
        for i, (text, conf, disputed) in enumerate(words)
    )
    blocks = [EngineBlock((EngineLine(engine_words),))]
    return build_result(blocks, META, _identity, tiers or Tiers(), norm or NormalizationConfig())


# ------------------------------------------------------------------ thresholds 0.85 / 0.60


def test_approved_threshold_defaults_are_the_same_everywhere() -> None:
    assert (Tiers().confident, Tiers().unreadable) == (0.85, 0.60)
    fields = Settings.model_fields
    assert fields["ocr_confident_threshold"].default == 0.85
    assert fields["ocr_unreadable_threshold"].default == 0.60
    assert config_from_options(dict(PATHS)).tiers == Tiers()


@pytest.mark.parametrize(
    ("confidence", "tier"),
    [
        (1.0, "confident"),
        (0.85, "confident"),  # exactly the confident threshold: confident (>=)
        (0.8499, "low"),
        (0.60, "low"),  # exactly the unreadable threshold: low (>=)
        (0.5999, "unreadable"),
        (0.0, "unreadable"),
    ],
)
def test_tier_boundaries(confidence: float, tier: str) -> None:
    assert Tiers().tier(confidence) == tier
    # The same through result assembly, for a word and for its (one-word) line.
    result = build([("متن", confidence, False)])
    assert result.lines[0].words[0].tier == tier
    assert result.lines[0].tier == tier
    assert result.lines[0].confidence == confidence


@pytest.mark.parametrize(
    ("confidence", "stored", "tier"),
    [
        (0.849996, 0.85, "confident"),  # rounded to 4 decimals before comparison
        (0.849949, 0.8499, "low"),
        (0.599996, 0.6, "low"),
        (0.599949, 0.5999, "unreadable"),
    ],
)
def test_confidence_is_rounded_to_4_decimals_before_the_comparison(
    confidence: float, stored: float, tier: str
) -> None:
    word = build([("متن", confidence, False)]).lines[0].words[0]
    assert (word.confidence, word.tier) == (stored, tier)


def test_line_confidence_is_the_character_weighted_mean_at_the_boundary() -> None:
    # (0.9 * 4 + 0.75 * 2) / 6 = 0.85 exactly -> confident line, with a "low" word in it.
    line = build([("کتاب", 0.9, False), ("ها", 0.75, False)]).lines[0]
    assert line.confidence == 0.85
    assert line.tier == "confident"
    assert [w.tier for w in line.words] == ["confident", "low"]
    assert line.min_confidence == 0.75


def test_unreadable_line_is_reported_as_an_unreadable_region() -> None:
    result = build([("متن", 0.5999, False)])
    assert result.lines[0].tier == "unreadable"
    assert [(u.reason, u.confidence) for u in result.unreadable] == [("low_confidence", 0.5999)]
    assert build([("متن", 0.60, False)]).unreadable == ()


# ------------------------------------------------------------------ N2-N5 at result level


def test_n5_changes_text_norm_and_never_text_raw() -> None:
    raw_words = [f"{RLM}نسخه{RLM}", f"{LRM}Python{LRM}", f"{ALM}۳"]
    result = build([(w, 0.95, False) for w in raw_words])
    line = result.lines[0]
    assert [w.text_raw for w in line.words] == raw_words
    assert line.text_raw == " ".join(raw_words)
    assert [w.text_norm for w in line.words] == ["نسخه", "Python", "3"]
    assert line.text_norm == "نسخه Python 3"
    assert line.applied_rules == ("N1", "N5")
    # text_raw also survives the worker -> bot boundary unchanged.
    back = OcrResult.from_json(result.to_json())
    assert back.lines[0].text_raw == line.text_raw
    assert [w.text_raw for w in back.lines[0].words] == raw_words


def test_n5_can_be_switched_off() -> None:
    raw = f"{LRM}Python{LRM}"
    line = build([(raw, 0.95, False)], NormalizationConfig(n5_strip_marks=False)).lines[0]
    assert (line.text_raw, line.text_norm, line.applied_rules) == (raw, raw, ())


def test_n2_and_n3_mappings_are_on_by_default() -> None:
    raw = ["۱۲٬۵۰۰٫۷۵", "۸۵٪", "سلام،"]  # the Arabic comma U+060C is not an N2 character
    line = build([(w, 0.95, False) for w in raw]).lines[0]
    assert [w.text_raw for w in line.words] == raw
    assert [w.text_norm for w in line.words] == ["12,500.75", "85%", "سلام،"]
    assert line.applied_rules == ("N1", "N2", "N3")
    off = build(
        [(w, 0.95, False) for w in raw],
        NormalizationConfig(n2_separators=False, n3_percent=False),
    ).lines[0]
    assert [w.text_norm for w in off.words] == ["12٬500٫75", "85٪", "سلام،"]


def test_n4_is_off_by_default_so_arabic_text_is_kept() -> None:
    arabic = ["كتاب", "علي"]  # Arabic Kaf U+0643, Arabic Yeh U+064A
    line = build([(w, 0.95, False) for w in arabic]).lines[0]
    assert [w.text_norm for w in line.words] == arabic
    assert line.text_norm == line.text_raw == "كتاب علي"
    assert "N4" not in line.applied_rules
    on = build([(w, 0.95, False) for w in arabic], NormalizationConfig(n4_yeh_kaf=True)).lines[0]
    assert on.text_norm == "کتاب علی"
    assert on.text_raw == "كتاب علي"  # never in text_raw


def test_approved_normalisation_defaults_are_the_same_everywhere() -> None:
    expected = NormalizationConfig(
        n2_separators=True, n3_percent=True, n4_yeh_kaf=False, n5_strip_marks=True
    )
    assert NormalizationConfig() == expected
    fields = Settings.model_fields
    assert fields["ocr_norm_separators"].default is True
    assert fields["ocr_norm_percent"].default is True
    assert fields["ocr_norm_yeh_kaf"].default is False
    assert fields["ocr_norm_strip_marks"].default is True
    assert config_from_options(dict(PATHS)).normalization == expected


# ------------------------------------------------------------------ disputed digits


@given(st.floats(min_value=0.0, max_value=1.0), st.floats(min_value=0.0, max_value=1.0))
def test_disputed_word_and_its_line_are_never_confident(conf: float, other: float) -> None:
    result = build([("۱۵", conf, True), ("تومان", other, False)])
    line = result.lines[0]
    assert line.words[0].disputed
    assert line.words[0].tier != "confident"
    assert line.tier != "confident"


def test_disputed_word_keeps_its_text_and_confidence() -> None:
    line = build([("۱۵", 0.97, True)]).lines[0]
    word = line.words[0]
    assert (word.text_raw, word.text_norm, word.confidence) == ("۱۵", "15", 0.97)
    assert (word.tier, line.tier) == ("low", "low")


def test_from_json_rejects_a_disputed_word_or_its_line_marked_confident() -> None:
    result = build([("۱۵", 0.97, True), ("تومان", 0.99, False)])
    data = result.to_json()
    data["lines"][0]["words"][0]["tier"] = "confident"
    with pytest.raises(OcrResultError):
        OcrResult.from_json(data)
    data = result.to_json()
    data["lines"][0]["tier"] = "confident"
    with pytest.raises(OcrResultError):
        OcrResult.from_json(data)
    assert OcrResult.from_json(result.to_json()) == result


def _w(text: str, x0: int, x1: int) -> EngineWord:
    return EngineWord(text, 0.95, (x0, 0, x1, 30))


def test_mark_disputed_flags_digit_words_another_reading_disagrees_with() -> None:
    best = [_w("۵", 0, 40), _w("تومان", 50, 150)]
    other = [_w("۱۵", 0, 45), _w("تومان", 50, 150)]
    marked = mark_disputed(best, [other])
    assert [w.disputed for w in marked] == [True, False]  # words without digits: never
    assert [w.text for w in marked] == ["۵", "تومان"]  # text is never changed


def test_mark_disputed_accepts_agreement_across_digit_scripts() -> None:
    best = [_w("۱۵", 0, 40)]
    assert not mark_disputed(best, [[_w("15", 0, 40)]])[0].disputed
    assert not mark_disputed(best, [[_w(f"{LRM}15", 0, 40)]])[0].disputed


def test_mark_disputed_flags_a_digit_word_missing_from_the_other_reading() -> None:
    assert mark_disputed([_w("۱۵", 0, 40)], [[_w("تومان", 100, 200)]])[0].disputed


def test_bot_marks_a_disputed_number_as_uncertain() -> None:
    from image_inspector.bot import messages_fa as fa

    result = build([("مبلغ", 0.99, False), ("۱۲۵۰", 0.99, True)])
    body = "\n".join(fa.ocr_result(result, []))
    assert f"1250{fa.LOW_CONFIDENCE_MARK}" in body
