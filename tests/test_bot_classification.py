"""Phase 5 Persian classification texts (bot/classify_fa.py) and the bot integration:
wording, ASCII digits, unknown and failure wording, the advisory disclaimer, and logs
without the label or any content."""

import re

import pytest

from image_inspector.bot import classify_fa as cfa
from image_inspector.bot import messages_fa as fa
from image_inspector.classify import ClassificationResult, classify
from image_inspector.classify.result import CLASSES, LABELS, REASONS, SCHEMA_VERSION
from image_inspector.logging_setup import configure_logging
from image_inspector.workers.supervisor import JobOutcome
from tests.support import class_images as ci
from tests.support import images
from tests.support.fake_telegram import message_update
from tests.support.ocr import make_result
from tests.test_bot import META, Factory, _h, make_harness  # noqa: F401 - pytest fixture

NON_ASCII_DIGITS = re.compile("[۰-۹٠-٩]")


def decided(
    label: str = "invoice_receipt", alternatives: tuple[str, ...] = ()
) -> ClassificationResult:
    scores = dict.fromkeys(CLASSES, 0.1)
    scores[label] = 0.85
    for alt in alternatives:
        scores[alt] = 0.7
    return ClassificationResult(
        SCHEMA_VERSION, "ok", "rules", label, 0.85, scores, alternatives,  # type: ignore[arg-type]
        ("invoice_keywords", "amounts"), {"lines": 7.0}, 4,
    )  # fmt: skip


def unknown(reason: str, alternatives: tuple[str, ...] = ()) -> ClassificationResult:
    scores = dict.fromkeys(CLASSES, 0.3)
    return ClassificationResult(
        SCHEMA_VERSION, "ok", "rules", "unknown", 0.0, scores, alternatives, (reason,), {}, 2
    )


def test_every_key_has_persian_text() -> None:
    assert set(cfa.NAME) == set(LABELS)
    assert set(cfa.REASON) == set(REASONS)
    for text in (*cfa.NAME.values(), *cfa.REASON.values(), cfa.NOTE):
        assert text
        assert chr(0x200C) * 2 not in text


def test_decided_section_shows_name_score_reasons_and_disclaimer() -> None:
    lines = cfa.classification_section(decided(alternatives=("document",)))
    text = "\n".join(lines)
    assert "فاکتور / رسید" in text
    assert "تخمینی" in text
    assert "امتیاز 85 از 100" in text
    assert cfa.REASON["invoice_keywords"] in text
    assert "سند / گواهی (70)" in text
    assert "احتمال دقیق نیست" in text
    assert "تأیید یا ثبت نمی" in text  # never approves or records anything
    assert not NON_ASCII_DIGITS.search(text)


@pytest.mark.parametrize("reason", ["low_evidence", "close_candidates", "blank_image"])
def test_unknown_section_never_claims_a_type(reason: str) -> None:
    result = unknown(reason, ("poster", "photo") if reason == "close_candidates" else ())
    text = "\n".join(cfa.classification_section(result))
    assert "نامشخص" in text
    assert cfa.REASON[reason] in text
    assert "از 100" not in text
    if reason == "close_candidates":
        assert "پوستر / آگهی" in text
    assert not NON_ASCII_DIGITS.search(text)


def test_failed_and_disabled_sections() -> None:
    failed = "\n".join(cfa.classification_section(ClassificationResult.failed(3)))
    assert "انجام نشد" in failed
    assert "اثری ندارد" in failed
    disabled = "\n".join(cfa.classification_section(None))
    assert "غیرفعال" in disabled


def test_reply_never_quotes_ocr_text_in_the_classification() -> None:
    sample = ci.invoice(5)
    ocr = ci.ocr_for(sample)
    section = "\n".join(cfa.classification_section(classify(sample.image, ocr)))
    for _, words in sample.rows:
        for word in words:
            assert word not in section


def test_ocr_reply_order_quality_then_type_then_text() -> None:
    ocr = make_result([[("مبلغ", 0.95), ("1250", 0.95)]])
    (text,) = fa.ocr_result(ocr, [], None, decided())
    assert text.index("کیفیت تصویر") < text.index("نوع تصویر") < text.index("📝 متن:")


def test_reply_without_text_still_has_the_type() -> None:
    ocr = make_result([])
    (text,) = fa.ocr_result(ocr, [], None, unknown("low_evidence"))
    assert "نامشخص" in text


def test_welcome_and_ocr_off_texts_no_longer_promise_later_versions() -> None:
    assert "نسخه" not in fa.welcome().split("راهنما")[0].split("تشخیص")[-1]
    assert "تشخیص نوع سند در نسخه" not in fa.welcome()
    assert "نسخه" not in fa.result([])


# ------------------------------------------------------------------ bot integration


@pytest.mark.asyncio
async def test_classification_shown_and_logged_without_label_or_content(
    make_harness: Factory,  # noqa: F811 - pytest fixture
    capsys: pytest.CaptureFixture[str],
) -> None:
    h = await _h(make_harness)
    configure_logging(h.ctx.settings)
    ocr = make_result([[("محرمانه", 0.95), ("4111111111111111", 0.95)]])
    h.runner.outcome = JobOutcome(
        "ok", metadata=META, duration_ms=12, ocr=ocr, classification=decided()
    )
    h.session.files["d"] = images.make_image("PNG")
    await h.feed(message_update(document=("d", "image/png", None, "x.png")))
    final = h.session.texts()[-1]
    assert "فاکتور / رسید" in final
    err = capsys.readouterr().err
    line = next(x for x in err.splitlines() if '"event":"classification_finished"' in x)
    for fragment in ('"status":"ok"', '"decided":true', '"classify_ms":4'):
        assert fragment in line
    assert "invoice" not in err
    assert "0.85" not in err
    assert "محرمانه" not in err
    assert "4111111111111111" not in err
    assert h.job_dirs() == []


@pytest.mark.asyncio
async def test_failed_classification_keeps_the_ocr_reply(
    make_harness: Factory,  # noqa: F811 - pytest fixture
    capsys: pytest.CaptureFixture[str],
) -> None:
    h = await _h(make_harness)
    configure_logging(h.ctx.settings)
    ocr = make_result([[("سلام", 0.95)]])
    h.runner.outcome = JobOutcome(
        "ok", metadata=META, duration_ms=12, ocr=ocr, classification=ClassificationResult.failed(9)
    )
    h.session.files["d"] = images.make_image("PNG")
    await h.feed(message_update(document=("d", "image/png", None, "x.png")))
    final = h.session.texts()[-1]
    assert final.startswith("✅ متن تصویر استخراج شد.")
    assert "سلام" in final
    assert "تشخیص نوع این تصویر انجام نشد" in final
    err = capsys.readouterr().err
    assert '"event":"classification_finished"' in err
    assert '"decided":false' in err
