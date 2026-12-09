"""Phase 5 classification units: lexicon, features, rules, decision and result schema.

The images are synthetic (tests/support/class_images.py). These tests show that each
rule responds to the features its category is defined by; they are not a measure of
accuracy on real photographs (PHASE_5.md §6).
"""

import contextlib
import copy
import json
import math
import random
from typing import Any

import pytest
from PIL import Image

from image_inspector.classify import ClassificationResult, classify
from image_inspector.classify import lexicon as lx
from image_inspector.classify.features import Features, extract
from image_inspector.classify.result import (
    CLASSES,
    FEATURE_NAMES,
    LABELS,
    MAX_FEATURES,
    REASONS,
    SCHEMA_VERSION,
    ClassificationResultError,
)
from image_inspector.classify.rules import (
    ALTERNATIVE_GAP,
    MIN_MARGIN,
    MIN_SCORE,
    RULES,
    decide,
    score,
)
from image_inspector.quality import analyse
from tests.support import class_images as ci
from tests.support.ocr import make_result

Z = chr(0x200C)


def classify_sample(sample: ci.Sample) -> ClassificationResult:
    ocr = ci.ocr_for(sample) if (sample.rows or sample.ink_regions) else None
    return classify(sample.image, ocr)


def features(**values: float) -> Features:
    base = dict.fromkeys(Features.__dataclass_fields__, 0.0)
    base.update(values)
    return Features(**base)


# ------------------------------------------------------------------ lexicon


def test_fold_matches_arabic_letters_zwnj_and_case() -> None:
    arabic_yeh_kaf = "ماليات"  # مالیات with Arabic yeh
    assert lx.invoice_hits(arabic_yeh_kaf) == 1
    assert lx.invoice_hits(f"صورت{Z}حساب") == 1  # ZWNJ removed: matches "صورتحساب"
    assert lx.invoice_hits("INVOICE No. 12") == 1
    assert lx.document_hits("This CERTIFIES that") == 1


def test_keywords_match_whole_words_only() -> None:
    assert lx.invoice_hits("totally") == 0
    assert lx.invoice_hits("taxi") == 0
    assert lx.invoice_hits("Total:") == 1
    assert lx.invoice_hits("total total total") == 1  # distinct entries, not repeats


def test_amounts_need_three_digits() -> None:
    assert lx.amounts("12 1,250 3.5 450000 7") == 2
    assert lx.amounts("no numbers") == 0


def test_lexicon_entries_are_already_folded() -> None:
    for word in (*lx.INVOICE, *lx.DOCUMENT):
        assert lx.fold(word).strip() == word.lower(), word


# ------------------------------------------------------------------ features


def test_feature_dict_is_bounded_and_numeric() -> None:
    sample = ci.document(1)
    values = extract(sample.image, ci.ocr_for(sample)).as_dict()
    assert set(values) == FEATURE_NAMES == set(Features.__dataclass_fields__)
    assert 0 < len(values) <= MAX_FEATURES
    assert all(isinstance(v, float) and math.isfinite(v) for v in values.values())


def test_screenshot_is_flat_photo_is_not() -> None:
    shot = extract(ci.screenshot(3).image, None)
    photo = extract(ci.photo(3).image, None)
    assert shot.flat_share > 0.55
    assert photo.flat_share < 0.05
    assert photo.palette > 4096


def test_table_has_a_ruled_grid() -> None:
    sample = next(s for s in (ci.chart_table(i) for i in range(20)) if s.rows[0][1][0] in ci.WORDS)
    f = extract(sample.image, None)
    assert f.h_lines >= 3
    assert f.v_lines >= 3


def test_receipt_shape_and_amounts_come_from_ocr() -> None:
    sample = ci.invoice(4, narrow=True)
    f = extract(sample.image, ci.ocr_for(sample))
    assert f.aspect <= 0.55
    assert f.invoice_hits >= 3
    assert f.amounts >= 3


def test_handwriting_ink_without_ocr_lines() -> None:
    sample = ci.handwriting(2)
    f = extract(sample.image, ci.ocr_for(sample))
    assert f.lines == 0
    assert f.unrecognised >= 0.5
    assert f.ink_share >= 0.02


def test_extract_accepts_any_mode_and_tiny_images() -> None:
    for mode in ("L", "LA", "P", "RGBA", "I;16", "CMYK", "1"):
        extract(Image.new(mode, (40, 30)), None)
    extract(Image.new("RGB", (1, 1)), None)


# ------------------------------------------------------------------ rules and decision


def test_every_rule_names_a_known_class_and_reason() -> None:
    for rule in RULES:
        assert rule.label in CLASSES
        assert rule.reason in REASONS
        assert 0 < rule.weight <= 1


def test_no_evidence_is_unknown_low_evidence() -> None:
    d = decide(features())
    assert d.label == "unknown"
    assert d.confidence == 0.0
    assert d.reasons == ("low_evidence",)


def test_blank_image_is_unknown_even_with_evidence() -> None:
    d = decide(features(flat_share=0.9, lines=3, palette=10), blank=True)
    assert d.label == "unknown"
    assert d.reasons == ("blank_image",)


def test_close_candidates_are_unknown_with_both_alternatives() -> None:
    # A text page with both certificate and invoice vocabulary.
    f = features(
        aspect=0.75,
        lines=6,
        short_lines=0.1,
        line_height_cv=0.1,
        document_hits=1,
        invoice_hits=3,
        amounts=4,
    )
    scores, _ = score(f)
    d = decide(f)
    ranked = sorted(scores.values(), reverse=True)
    assert ranked[0] - ranked[1] < MIN_MARGIN
    assert d.label == "unknown"
    assert d.reasons == ("close_candidates",)
    assert len(d.alternatives) == 2


def test_clear_winner_lists_close_alternatives_only() -> None:
    f = features(lines=12, line_height_cv=0.1, short_lines=0.1, document_hits=2, amounts=4)
    d = decide(f)
    assert d.label == "document"
    assert d.confidence >= MIN_SCORE
    for alt in d.alternatives:
        assert d.scores[alt] >= d.confidence - ALTERNATIVE_GAP
    assert 1 <= len(d.reasons) <= 4


def test_scores_are_capped() -> None:
    f = features(lines=12, invoice_hits=5, amounts=9, aspect=0.4)
    scores, _ = score(f)
    assert all(0.0 <= s <= 1.0 for s in scores.values())


@pytest.mark.parametrize("label", ci.LABELS)
def test_each_synthetic_category_is_recognised(label: str) -> None:
    """Held-out seeds (the rules were tuned on seeds 0-14): synthetic evidence only."""
    hits = sum(classify_sample(ci.GENERATORS[label](seed)).label == label for seed in (2001, 2002))
    assert hits == 2


def test_uncertain_inputs_fall_back_to_unknown() -> None:
    rng = random.Random(5)
    for _ in range(4):
        tone = rng.randint(0, 255)
        image = Image.new("RGB", (600, 400), (tone, tone, tone))
        assert classify(image, None, analyse(image)).label == "unknown"
    assert classify(Image.effect_noise((500, 500), 50).convert("RGB")).label == "unknown"


def test_classifier_is_deterministic() -> None:
    sample = ci.poster(7)
    a = classify_sample(sample).to_json()
    b = classify_sample(sample).to_json()
    a.pop("duration_ms")
    b.pop("duration_ms")
    assert a == b


def test_ocr_text_alone_never_decides() -> None:
    """A keyword-only OCR result on a blank-ish canvas is not enough for a class."""
    ocr = make_result([[("invoice", 0.95)]])
    result = classify(Image.new("RGB", (300, 300), "white"), ocr)
    assert result.scores["invoice_receipt"] < MIN_SCORE


# ------------------------------------------------------------------ result schema


def ok_json() -> dict[str, Any]:
    return classify_sample(ci.invoice(3)).to_json()


def test_round_trip() -> None:
    result = classify_sample(ci.invoice(3))
    assert result.status == "ok"
    assert result.schema_version == SCHEMA_VERSION
    assert result.mode == "rules"
    again = ClassificationResult.from_json(json.loads(json.dumps(result.to_json())))
    assert again == result


def test_failed_round_trip() -> None:
    failed = ClassificationResult.failed(7)
    assert not failed.decided
    assert ClassificationResult.from_json(failed.to_json()) == failed


def _mutations() -> list[tuple[str, Any]]:
    return [
        ("schema_version", 2),
        ("schema_version", True),
        ("status", "maybe"),
        ("mode", "clip"),
        ("label", "passport"),
        ("confidence", 1.5),
        ("confidence", float("nan")),
        ("confidence", "0.9"),
        ("scores", {}),
        ("scores", {c: 2.0 for c in CLASSES}),
        ("alternatives", ["document", "document"]),
        ("alternatives", ["document", "photo", "poster"]),
        ("alternatives", ["passport"]),
        ("reasons", ["text says hello"]),
        ("reasons", ["amounts", "amounts"]),
        ("features", {"x" * 40: 1.0}),
        ("features", {f"f{i}": 1.0 for i in range(MAX_FEATURES + 1)}),
        ("duration_ms", -1),
        ("duration_ms", 1.5),
    ]


@pytest.mark.parametrize(("key", "value"), _mutations())
def test_invalid_fields_are_rejected_without_echo(key: str, value: object) -> None:
    data = ok_json()
    data[key] = value
    with pytest.raises(ClassificationResultError) as info:
        ClassificationResult.from_json(data)
    assert str(value) not in str(info.value) or str(value) in ("2", "True")


def test_missing_and_extra_keys_are_rejected() -> None:
    data = ok_json()
    del data["features"]
    with pytest.raises(ClassificationResultError):
        ClassificationResult.from_json(data)
    data = ok_json()
    data["text"] = "secret"
    with pytest.raises(ClassificationResultError):
        ClassificationResult.from_json(data)
    with pytest.raises(ClassificationResultError):
        ClassificationResult.from_json([1, 2])


def test_label_must_match_its_score() -> None:
    data = ok_json()
    assert data["label"] != "unknown"
    data["confidence"] = 0.01
    with pytest.raises(ClassificationResultError):
        ClassificationResult.from_json(data)
    data = ok_json()
    data["alternatives"] = [data["label"]]
    with pytest.raises(ClassificationResultError):
        ClassificationResult.from_json(data)


def test_failed_result_must_be_empty() -> None:
    data = ClassificationResult.failed(1).to_json()
    data["label"] = "photo"
    with pytest.raises(ClassificationResultError):
        ClassificationResult.from_json(data)
    data = ClassificationResult.failed(1).to_json()
    data["scores"] = ok_json()["scores"]
    with pytest.raises(ClassificationResultError):
        ClassificationResult.from_json(data)


def test_random_fuzz_never_raises_other_errors() -> None:
    rng = random.Random(11)
    base = ok_json()
    for _ in range(300):
        data = copy.deepcopy(base)
        key = rng.choice(sorted(data))
        data[key] = rng.choice([None, 0, -1, 1e309, "", [], {}, ["x"], {"a": "b"}, True])
        with contextlib.suppress(ClassificationResultError):
            ClassificationResult.from_json(data)


def test_labels_cover_the_owner_categories() -> None:
    assert set(LABELS) == {
        "document",
        "invoice_receipt",
        "screenshot",
        "poster",
        "handwriting",
        "chart_table",
        "photo",
        "unknown",
    }


def test_printed_page_that_ocr_missed_is_not_called_handwriting() -> None:
    """Seen with the real engine on bordered certificates: one implausibly tall "line"
    and no other text. That is an OCR failure, not evidence of handwriting."""
    page = ci.document(5001)
    w, h = page.image.size
    missed = ci.Sample(page.image, "document", [((w // 4, h // 10, w // 2, h * 6 // 10), ["x"])])
    result = classify_sample(missed)
    assert result.label != "handwriting"
    assert result.features["lines"] == 0
    assert result.features["unread_regions"] == 1


def test_handwriting_needs_several_unread_regions() -> None:
    sample = ci.handwriting(3)
    few = ci.Sample(sample.image, "handwriting", [], sample.ink_regions[:2])
    assert classify_sample(few).label != "handwriting"
    assert classify_sample(sample).label == "handwriting"
