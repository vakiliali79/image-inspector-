"""Phase 6 scores (report/scores.py): bounded, deterministic, explained, and honest about
what could not be computed."""

import pytest

from image_inspector.quality.result import QualityResult
from image_inspector.report import scores as sc
from tests.support.ocr import make_result
from tests.test_bot_quality import issue, result_with


def test_quality_score_missing_stages_are_not_guessed() -> None:
    assert sc.quality_score(None) == sc.Score(None, missing="disabled")
    failed = sc.quality_score(QualityResult.failed(10, 10, 1))
    assert failed.value is None
    assert failed.missing == "failed"
    assert failed.factors == ()


def test_quality_score_no_issues_is_100_without_factors() -> None:
    assert sc.quality_score(result_with()) == sc.Score(100, ())


@pytest.mark.parametrize(("severity", "points"), sorted(sc.SEVERITY_PENALTY.items()))
def test_quality_score_detected_and_possible_penalties(severity: str, points: float) -> None:
    detected = sc.quality_score(result_with(issue("blur", "detected", severity)))
    possible = sc.quality_score(result_with(issue("blur", "possible", severity)))
    assert detected.value == round(100 - points)
    assert possible.value == round(100 - points * sc.POSSIBLE_FACTOR)
    assert possible.value is not None
    assert detected.value is not None
    assert possible.value > detected.value  # an uncertain issue costs less
    assert detected.factors == (sc.Factor("blur", points),)
    assert possible.factors == (sc.Factor("blur", points * sc.POSSIBLE_FACTOR, True),)


def test_quality_score_blank_image_is_zero_and_clamped() -> None:
    blank = sc.quality_score(result_with(issue("blank_image", "detected", "high")))
    assert blank.value == 0
    many = result_with(*(issue(t, "detected", "critical") for t in ("blur", "glare", "skewed")))
    assert sc.quality_score(many).value == 0


def test_quality_score_factors_top_three_by_points_stable() -> None:
    q = result_with(
        issue("skewed", "detected", "low"),
        issue("blur", "detected", "high"),
        issue("glare", "possible", "medium"),
        issue("low_contrast", "detected", "medium"),
        issue("rotated", "detected", "high"),
    )
    score = sc.quality_score(q)
    assert [f.key for f in score.factors] == ["blur", "rotated", "low_contrast"]
    assert len(score.factors) == sc.MAX_FACTORS
    assert score == sc.quality_score(q)  # deterministic


def test_quality_score_is_monotonic_in_issues() -> None:
    values = []
    issues = []
    for t in ("blur", "glare", "skewed", "rotated"):
        issues.append(issue(t, "detected", "medium"))
        value = sc.quality_score(result_with(*issues)).value
        assert value is not None
        values.append(value)
    assert values == sorted(values, reverse=True)


def test_readability_not_computed_without_ocr_or_text() -> None:
    assert sc.readability_score(None, None) == sc.Score(None, missing="no_ocr")
    empty = make_result([])
    assert sc.readability_score(empty, result_with()).missing == "no_text"


def test_readability_confident_clean_text_is_high() -> None:
    ocr = make_result([[("سلام", 0.96), ("دنیا", 0.95)], [("Invoice", 0.97)]])
    score = sc.readability_score(ocr, result_with())
    assert score.value is not None
    assert score.value >= 97
    assert all(f.points >= sc.MIN_FACTOR_POINTS for f in score.factors)


def test_readability_drops_with_uncertain_and_unreadable_text() -> None:
    good = make_result([[("سلام", 0.95)], [("دنیا", 0.95)]])
    low = make_result([[("سلام", 0.55)], [("دنیا", 0.95)]])
    bad = make_result([[("سلام", 0.10)], [("دنیا", 0.05)]])
    values = [sc.readability_score(r, None).value for r in (good, low, bad)]
    assert None not in values
    assert values == sorted(values, reverse=True)  # type: ignore[type-var]
    assert values[0] != values[2]
    keys = {f.key for f in sc.readability_score(bad, None).factors}
    assert "unreadable" in keys


def test_readability_takes_half_of_text_quality_issues_only() -> None:
    ocr = make_result([[("سلام", 0.95)]])
    base = sc.readability_score(ocr, result_with()).value
    blur = sc.readability_score(ocr, result_with(issue("blur", "detected", "high"))).value
    skew = sc.readability_score(ocr, result_with(issue("skewed", "detected", "high"))).value
    assert base is not None
    assert blur is not None
    expected = sc.SEVERITY_PENALTY["high"] * sc.TEXT_ISSUE_SHARE
    assert abs((base - blur) - expected) <= 1  # each score is rounded separately
    assert skew == base  # skew is not a text-readability issue
    failed = sc.readability_score(ocr, QualityResult.failed(10, 10, 1))
    assert failed.value == base  # a failed quality stage is not treated as an issue


def test_scores_always_within_bounds() -> None:
    ocr = make_result([[("a", 0.0)]] * 5, not_recognised=[(0, 0, 5, 5)] * 20)
    worst = result_with(*(issue(t, "detected", "critical") for t in sorted(sc.TEXT_ISSUES)))
    for score in (sc.readability_score(ocr, worst), sc.quality_score(worst)):
        assert score.value is not None
        assert 0 <= score.value <= 100
