"""Phase 4 Persian quality report (bot/quality_fa.py): wording, digits, layout."""

import re

import pytest

from image_inspector.bot import messages_fa as fa
from image_inspector.bot import quality_fa as qfa
from image_inspector.quality import analyse
from image_inspector.quality.result import (
    CHECKS,
    EXPLANATIONS,
    ISSUE_TYPES,
    NOT_APPLICABLE_REASONS,
    SEVERITIES,
    QualityCheck,
    QualityIssue,
    QualityResult,
)
from tests.support import quality_images as qi
from tests.support.ocr import make_result

NON_ASCII_DIGITS = re.compile("[۰-۹٠-٩]")


def result_with(*issues: QualityIssue, width: int = 1000, height: int = 800) -> QualityResult:
    reported = {i.check for i in issues}
    checks = tuple(QualityCheck(name, "issue" if name in reported else "ok") for name in CHECKS)
    return QualityResult(1, "ok", width, height, checks, issues, 5)


def issue(
    issue_type: str,
    status: str = "detected",
    severity: str = "medium",
    explanation: str | None = None,
    regions: tuple[tuple[int, int, int, int], ...] = (),
    metrics: dict[str, float] | None = None,
) -> QualityIssue:
    return QualityIssue(
        issue_type,
        status,  # type: ignore[arg-type]
        severity,  # type: ignore[arg-type]
        0.734,
        explanation or issue_type,
        issue_type,
        regions,
        metrics
        or {
            "angle": -5.0,
            "degrees": 90.0,
            "short_side": 300.0,
            "quality": 20.0,
            "text_line_height": 9.0,
            "mean": 40.0,
        },
    )


def test_every_key_has_persian_text() -> None:
    assert set(qfa.TITLE) == set(qfa.SUGGESTION) == set(ISSUE_TYPES)
    assert set(qfa.NOT_APPLICABLE) == NOT_APPLICABLE_REASONS
    assert set(qfa.SEVERITY) == set(qfa.SEVERITY_ICON) == set(SEVERITIES)
    for key, issue_type in EXPLANATIONS.items():
        for status in ("detected", "possible"):
            text = qfa._explanation(
                issue(issue_type, status, explanation=key), status == "detected"
            )
            assert text, (key, status)


@pytest.mark.parametrize("issue_type", sorted(ISSUE_TYPES))
@pytest.mark.parametrize("status", ["detected", "possible"])
def test_issue_block_structure(issue_type: str, status: str) -> None:
    lines = qfa.issue_block(issue(issue_type, status), 1000, 800)
    text = "\n".join(lines)
    assert "شدت: متوسط" in text
    assert "اطمینان: 73%" in text
    assert "👈" in text
    assert not NON_ASCII_DIGITS.search(text)
    if status == "possible":
        assert lines[0].split(" ", 1)[1].startswith("احتمال ")
        assert "قطعی نیست" in text
    else:
        assert "احتمال" not in lines[0]
        assert "قطعی نیست" not in lines[1]
    assert all(len(line) <= 120 for line in lines)  # short lines for phones


def test_possible_wording_never_asserts() -> None:
    for issue_type in ("blur", "glare", "text_cut_at_edge", "document_edge_cut", "skewed"):
        text = qfa._explanation(issue(issue_type, "possible"), detected=False)
        assert "قطعی نیست" in text or "ممکن است" in text, issue_type


def test_positions_are_words_not_pixels() -> None:
    assert qfa.position((0, 0, 100, 100), 900, 900) == "بالا، چپ"
    assert qfa.position((800, 800, 900, 900), 900, 900) == "پایین، راست"
    assert qfa.position((400, 400, 500, 500), 900, 900) == "وسط"
    assert qfa.position((400, 0, 500, 100), 900, 900) == "بالا"
    assert qfa.position((800, 400, 900, 500), 900, 900) == "راست"
    glare = issue("glare", regions=((700, 50, 900, 200),))
    text = "\n".join(qfa.issue_block(glare, 1000, 800))
    assert "محدوده: بالا، راست" in text
    assert "700" not in text
    assert "900" not in text


def test_cropping_regions_name_the_side() -> None:
    cut = issue("text_cut_at_edge", regions=((900, 100, 1000, 700), (0, 750, 300, 800)))
    text = "\n".join(qfa.issue_block(cut, 1000, 800))
    assert "محدوده: لبهٔ راست و پایین" in text


def test_section_no_issues_lists_skipped_checks() -> None:
    checks = tuple(
        QualityCheck(name, "not_applicable", "not_jpeg") if name == "jpeg" else
        QualityCheck(name, "ok") for name in CHECKS
    )  # fmt: skip
    lines = qfa.quality_section(QualityResult(1, "ok", 10, 10, checks, (), 1))
    text = "\n".join(lines)
    assert lines[0].startswith("🟢")
    assert "بررسی نشد: فشرده" in text
    assert "JPEG نیست" in text
    assert "تخمینی" not in text  # no confidence shown, no disclaimer needed


def test_section_counts_detected_and_possible_and_caps_the_list() -> None:
    many = tuple(issue(t, "possible" if i % 2 else "detected") for i, t in enumerate(ISSUE_TYPES))
    text = "\n".join(qfa.quality_section(result_with(*many)))
    detected = sum(1 for i in many if i.status == "detected")
    assert f"{detected} مشکل و {len(many) - detected} مورد احتمالی" in text
    assert f"{len(many) - qfa.MAX_SHOWN} مورد" in text
    assert text.count("👈") == qfa.MAX_SHOWN
    assert "نه احتمال دقیق" in text


def test_section_failed_and_disabled() -> None:
    (failed,) = qfa.quality_section(QualityResult.failed(10, 10, 1))
    assert "انجام نشد" in failed
    assert "استخراج متن" in failed
    (disabled,) = qfa.quality_section(None)
    assert "غیرفعال" in disabled


def test_ocr_reply_puts_quality_and_classification_before_text() -> None:
    ocr = make_result([[("مبلغ", 0.95), ("1250", 0.95)]])
    quality = result_with(issue("blur"))
    (text,) = fa.ocr_result(ocr, ["• قالب: PNG"], quality)
    assert text.index("تاری تصویر") < text.index("تشخیص نوع تصویر") < text.index("📝 متن:")
    assert "هنوز فعال نیست" not in text  # the Phase 4 placeholder is gone
    assert "تحلیل کیفیت و تشخیص نوع سند هنوز فعال نیست" not in text
    assert not NON_ASCII_DIGITS.search(text)


def test_report_from_real_analysis_fits_a_telegram_message() -> None:
    doc = qi.document(page=205)
    image = qi.blur(qi.glare(qi.skew(qi.downscale(doc.image, 300), 8), (0.5, 0.4)), 1.5)
    quality = analyse(image, None)
    ocr = make_result([[("word", 0.9)]] * 3)
    texts = fa.ocr_result(ocr, [], quality)
    assert all(len(t) <= fa.MESSAGE_LIMIT for t in texts)
    assert "کیفیت تصویر" in texts[0]
    assert not NON_ASCII_DIGITS.search("\n".join(texts))
