"""Phase 6 Persian report (report/model.py + bot/report_fa.py): structure, ASCII digits,
full and unchanged OCR text, uncertain text, missing and failed stages, estimates worded
as estimates, the TXT, snapshots, and the absence of any persistence or financial action.

Snapshots live in ``tests/fixtures/report/``; regenerate with ``II_UPDATE_SNAPSHOTS=1``
after an intended wording change, and review the diff.
"""

import ast
import copy
import os
import re
from pathlib import Path

import pytest

from image_inspector.bot import report_fa as rfa
from image_inspector.classify import ClassificationResult
from image_inspector.classify.result import CLASSES, SCHEMA_VERSION
from image_inspector.ocr.result import OcrResult
from image_inspector.quality.result import QualityResult
from image_inspector.report import layout as lo
from image_inspector.report.model import Report, build_report, presentation
from image_inspector.workers.protocol import ImageMetadata
from tests.support.ocr import make_result
from tests.support.report_txt import split_txt
from tests.test_bot_classification import decided, unknown
from tests.test_bot_quality import issue, result_with
from tests.test_report_layout import plain

NON_ASCII_DIGITS = re.compile("[۰-۹٠-٩]")
BIDI = re.compile("[\u200e\u200f\u061c\u202a-\u202e\u2066-\u2069]")
ROOT = Path(__file__).resolve().parents[1]
SNAPSHOTS = ROOT / "tests" / "fixtures" / "report"
META = ImageMetadata("JPEG", 1000, 800, 1000, 800, 1, False, 1, 5)
FACTS = ["• قالب: JPEG", "• ابعاد: 1000 × 800 پیکسل"]


def report(
    ocr: OcrResult | None,
    quality: QualityResult | None = None,
    classification: ClassificationResult | None = None,
    *,
    detail: str = "short",
    list_uncertain: bool = True,
) -> Report:
    return build_report(
        metadata=META,
        ocr=ocr,
        quality=quality,
        classification=classification,
        facts=FACTS,
        detail=detail,  # type: ignore[arg-type]
        list_uncertain=list_uncertain,
    )


def shown(rendered: rfa.Rendered) -> str:
    return "\n".join(plain(m) for m in rendered.messages)


def photo_class() -> ClassificationResult:
    scores = dict.fromkeys(CLASSES, 0.1)
    scores["photo"] = 0.78
    return ClassificationResult(
        SCHEMA_VERSION, "ok", "rules", "photo", 0.78, scores, (),
        ("natural_texture", "colourful"), {}, 3,
    )  # fmt: skip


# ----------------------------------------------------------------------- scenarios


def document() -> tuple[OcrResult, QualityResult, ClassificationResult]:
    ocr = make_result(
        [
            [("فاکتور", 0.96), ("فروش", 0.95), ("شماره", 0.94), ("۱۲۳۴", 0.93)],
            [("تاریخ", 0.95), ("1403/05/12", 0.92)],
            [("جمع", 0.95), ("کل:", 0.90), ("۲٬۵۰۰٬۰۰۰", 0.62), ("ریال", 0.95)],
            [("Total", 0.97), ("<b>&amp;</b>", 0.91)],
        ]
    )
    quality = result_with(issue("glare", "possible", "medium", regions=((700, 100, 900, 200),)))
    return ocr, quality, decided()


def photo_without_text() -> tuple[OcrResult, QualityResult, ClassificationResult]:
    return make_result([]), result_with(), photo_class()


def degraded() -> tuple[OcrResult, QualityResult, ClassificationResult]:
    ocr = make_result(
        [
            [("مبلغ", 0.72), ("لغ", 0.12), ("x", 0.20), ("قابل", 0.90)],
            [("??", 0.05)],
            [("ریال", 0.70)],
        ],
        not_recognised=[(10, 300, 400, 360), (500, 300, 990, 360)],
    )
    quality = result_with(
        issue("blur", "detected", "critical"),
        issue("low_contrast", "detected", "high"),
        issue("underexposed", "possible", "medium"),
    )
    return ocr, quality, unknown("low_evidence")


SCENARIOS = {"document": document, "photo": photo_without_text, "degraded": degraded}


def snapshot(rendered: rfa.Rendered) -> str:
    parts = [f"txt: {rendered.txt_reason}"]
    for i, message in enumerate(rendered.messages, 1):
        parts += [f"===== message {i} ({lo.utf16_len(message)} UTF-16 units) =====", message]
    return "\n".join(parts) + "\n"


@pytest.mark.parametrize("detail", ["short", "full"])
@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_snapshot(name: str, detail: str) -> None:
    ocr, quality, cls = SCENARIOS[name]()
    actual = snapshot(rfa.render(report(ocr, quality, cls, detail=detail)))
    path = SNAPSHOTS / f"{name}_{detail}.txt"
    if os.environ.get("II_UPDATE_SNAPSHOTS") == "1":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(actual, encoding="utf-8")
    assert actual == path.read_text(encoding="utf-8")


# ----------------------------------------------------------------- structure, digits


@pytest.mark.parametrize("detail", ["short", "full"])
@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_every_report_has_scores_safety_and_ascii_digits(name: str, detail: str) -> None:
    ocr, quality, cls = SCENARIOS[name]()
    rendered = rfa.render(report(ocr, quality, cls, detail=detail), attach_txt=True)
    text = shown(rendered)
    assert len(rendered.messages) <= rfa.MAX_MESSAGES
    assert "امتیازها (تخمینی)" in text
    assert "کیفیت تصویر" in text
    assert "خوانایی متن" in text
    assert rfa.SCORE_NOTE in text
    assert rfa.SAFETY in text
    assert not NON_ASCII_DIGITS.search("\n".join(rendered.messages))
    assert rendered.txt is not None
    parts = split_txt(rendered.txt)
    # Digits are ASCII everywhere except the raw section, which is OCR output verbatim.
    assert not NON_ASCII_DIGITS.search(parts.report)
    assert not NON_ASCII_DIGITS.search("\n".join(parts.norm))


def test_section_order_document_short() -> None:
    text = shown(rfa.render(report(*document())))
    order = [
        "✅ متن تصویر استخراج شد.",
        "امتیازها (تخمینی)",
        "خلاصهٔ متن",
        "مشکلات کیفیت تصویر",
        "پیشنهاد برای عکس بهتر",
        "فاکتور / رسید",
        "بخش\u200cهای نامطمئن",
        rfa.SAFETY,
        "متن استخراج\u200cشده",
    ]
    positions = [text.index(marker) for marker in order]
    assert positions == sorted(positions)
    assert text.startswith("✅ متن تصویر استخراج شد.")


def test_persian_digits_in_ocr_text_are_shown_as_ascii() -> None:
    rendered = rfa.render(report(*document()), attach_txt=True)
    text = shown(rendered)
    assert "1234" in text
    assert "2,500,000" in text  # Phase 3 rule N2 gives text_norm ASCII separators
    assert "1403/05/12" in text


# ------------------------------------------------------ text preservation, no mutation


def test_full_text_in_order_from_text_norm() -> None:
    ocr, quality, cls = document()
    rep = report(ocr, quality, cls)
    words = [presentation(w.text_norm) for line in ocr.lines for w in line.words]
    shown_words = [p.text for line in rep.text for p in line.parts]
    assert shown_words == words
    text = shown(rfa.render(rep))
    body = text[text.index("📝 متن استخراج") :]
    position = 0
    for word in words:  # every word, in reading order, after digit normalisation
        found = body.index(lo.to_html(lo.Line(word)).replace("&lt;", "<").replace("&gt;", ">")
                           .replace("&amp;", "&"), position)  # fmt: skip
        position = found


def test_extracted_text_is_code_point_equal_to_text_norm() -> None:
    """Logical order is unchanged from OCR to the message and the TXT: each confident
    line is exactly its words' ``text_norm`` joined by spaces (after the final N1 pass,
    which is a no-op on ``text_norm``)."""
    ocr = make_result(
        [
            [("سلام", 0.95), ("Hello", 0.95), ("۱۲٫۵٪", 0.95), ("می\u200cشود", 0.95)],
            [("2024-01-05", 0.95), ("کد:", 0.95), ("A&B", 0.95)],
        ]
    )
    expected = [" ".join(w.text_norm for w in line.words) for line in ocr.lines]
    rendered = rfa.render(report(ocr), attach_txt=True)
    message_lines = shown(rendered).splitlines()
    assert message_lines[-len(expected) :] == expected
    assert rendered.txt is not None
    parts = split_txt(rendered.txt)
    assert parts.report.splitlines()[-len(expected) :] == expected
    assert parts.norm == expected
    assert "\u200c" in expected[0]  # ZWNJ survives


def test_report_does_not_modify_stage_results() -> None:
    ocr, quality, cls = document()
    before = (copy.deepcopy(ocr.to_json()), quality.to_json(), cls.to_json())
    raw = [w.text_raw for line in ocr.lines for w in line.words]
    for detail in ("short", "full"):
        rfa.render(report(ocr, quality, cls, detail=detail), attach_txt=True)
    assert (ocr.to_json(), quality.to_json(), cls.to_json()) == before
    assert [w.text_raw for line in ocr.lines for w in line.words] == raw
    assert "۱۲۳۴" in raw  # the source keeps its Persian digits; only the copy changes


def test_bidi_controls_are_removed_from_the_presentation_copy_only() -> None:
    sneaky = "\u202ex\u202c" + "\u200fy\u2066z\u2069"
    ocr = make_result([[(sneaky, 0.95)]])
    rendered = rfa.render(report(ocr), attach_txt=True)
    assert not BIDI.search("\n".join(rendered.messages))
    assert rendered.txt is not None
    parts = split_txt(rendered.txt)
    assert not BIDI.search(parts.report)
    assert "xyz" in shown(rendered)
    raw = [line.text_raw for line in ocr.lines]
    assert BIDI.search("".join(raw))
    assert parts.raw == raw  # the raw section keeps them: it is the OCR output verbatim


def test_ocr_text_with_markup_is_escaped() -> None:
    rendered = rfa.render(report(*document()), attach_txt=True)
    html_text = "\n".join(rendered.messages)
    assert "<b>&amp;</b>" not in html_text.replace("&lt;b&gt;&amp;amp;&lt;/b&gt;", "")
    assert "&lt;b&gt;&amp;amp;&lt;/b&gt;" in html_text
    assert "<b>&amp;</b>" in shown(rendered)
    tags = re.findall(r"</?[a-z]+>", html_text)
    assert set(tags) <= {"<b>", "</b>"}
    assert rendered.txt is not None
    assert "<b>&amp;</b>" in rendered.txt.decode("utf-8")  # TXT: the text itself


# --------------------------------------------------------------- uncertain and unknown


def test_uncertain_words_are_marked_never_guessed() -> None:
    ocr, quality, cls = degraded()
    rep = report(ocr, quality, cls, detail="full")
    text = shown(rfa.render(rep))
    assert rfa.LOW_MARK in text
    assert rfa.UNREADABLE_MARK in text
    assert "ریال(?)" in text
    assert "خطوط نامطمئن" in text
    assert "محل نواحی ناخوانا" in text
    assert all(line.uncertain for line in rep.text)
    unreadable = [p for line in rep.text for p in line.parts if p.kind == "unreadable"]
    assert unreadable
    assert all(p.text == "" for p in unreadable)  # nothing guessed


def test_uncertain_list_follows_the_setting() -> None:
    ocr, quality, cls = degraded()
    off = shown(rfa.render(report(ocr, quality, cls, detail="full", list_uncertain=False)))
    assert "خطوط نامطمئن:" not in off
    assert "محل نواحی ناخوانا" in off  # the count and positions are still reported


def test_unknown_classification_is_not_presented_as_a_type() -> None:
    text = shown(rfa.render(report(*degraded())))
    assert "نوع تصویر مشخص نشد" in text or "نامشخص" in text
    for name in ("فاکتور / رسید", "عکس"):
        assert name not in text.split("نوع تصویر", 1)[-1].split("\n")[0]


def test_classification_is_labelled_an_estimate() -> None:
    text = shown(rfa.render(report(*document())))
    assert "فاکتور / رسید" in text
    assert "تخمین" in text or "قطعی نیست" in text


# ------------------------------------------------------------ missing and failed stages


def test_missing_and_failed_stages_are_explained() -> None:
    ocr = make_result([[("سلام", 0.95)]])
    disabled = shown(rfa.render(report(ocr, None, None)))
    assert "کیفیت تصویر: محاسبه نشد (تحلیل کیفیت در این نسخه غیرفعال است)" in disabled
    failed = shown(
        rfa.render(report(ocr, QualityResult.failed(10, 10, 1), ClassificationResult.failed(1)))
    )
    assert "کیفیت تصویر: محاسبه نشد (تحلیل کیفیت این تصویر انجام نشد)" in failed
    assert "تشخیص نوع این تصویر انجام نشد" in failed
    assert "سلام" in failed  # the OCR text is still reported


def test_no_text_is_reported_without_a_readability_score() -> None:
    text = shown(rfa.render(report(*photo_without_text())))
    assert text.startswith("🔍 متنی در این تصویر شناسایی نشد.")
    assert "خوانایی متن: محاسبه نشد (متنی پیدا نشد)" in text
    assert "📝 متن استخراج" not in text
    assert "کیفیت تصویر: 100 از 100" in text


def test_ocr_disabled_report() -> None:
    text = shown(rfa.render(report(None, result_with(), None)))
    assert text.startswith("ℹ️ استخراج متن غیرفعال است.")
    assert "خوانایی متن: محاسبه نشد (استخراج متن غیرفعال است)" in text


def test_orientation_and_truncation_notes() -> None:
    ocr = make_result([[("سلام", 0.95)]], orientation=180)
    text = shown(rfa.render(report(ocr)))
    assert "180 درجه" in text


def test_possible_quality_issue_is_not_asserted() -> None:
    text = shown(rfa.render(report(*document())))
    assert "احتمال بازتاب نور" in text
    assert "قطعی نیست" in text


def test_suggestions_are_deduplicated_and_only_for_reported_issues() -> None:
    q = result_with(issue("blur", "detected", "high"))
    text = shown(rfa.render(report(make_result([[("a", 0.9)]]), q)))
    assert "پیشنهاد برای عکس بهتر" in text
    clean = shown(rfa.render(report(make_result([[("a", 0.9)]]), result_with())))
    assert "پیشنهاد برای عکس بهتر" not in clean


# ---------------------------------------------------------------- length and the TXT


def long_ocr(lines: int) -> OcrResult:
    """``lines`` lines of eight words (OCR keeps at most 400 lines: Phase 3 limit)."""
    words = ("متن", "طولانی", "برای", "آزمون", "تقسیم", "پیام", "گزارش")
    return make_result([[(f"کلمه{i}", 0.95), *((w, 0.9) for w in words)] for i in range(lines)])


def test_long_report_sends_summary_and_full_txt() -> None:
    ocr = long_ocr(400)
    rendered = rfa.render(report(ocr, result_with(), decided()))
    assert rendered.txt_reason == "long"
    assert rendered.txt is not None
    assert len(rendered.messages) <= rfa.MAX_MESSAGES
    assert all(lo.utf16_len(m) <= lo.MESSAGE_LIMIT for m in rendered.messages)
    text = shown(rendered)
    assert rfa.TXT_NAME in text
    assert "📝 متن استخراج" not in text  # the text is in the attachment
    parts = split_txt(rendered.txt)
    assert parts.report.startswith(rfa.TITLE + "\n")
    assert rfa.SAFETY in parts.report
    words = [w.text_norm for line in ocr.lines for w in line.words]
    assert parts.report.split()[-len(words) :] == words  # the whole text, in order
    assert parts.norm == [line.text_norm for line in ocr.lines]
    assert parts.raw == [line.text_raw for line in ocr.lines]


def test_txt_threshold_between_three_and_four_messages() -> None:
    def messages_for(n: int) -> int:
        return len(lo.split_messages(rfa.report_lines(report(long_ocr(n)))))

    low, high = 1, 400  # bisect for the largest text that still fits
    assert messages_for(low) <= rfa.MAX_MESSAGES < messages_for(high)
    while high - low > 1:
        mid = (low + high) // 2
        low, high = (mid, high) if messages_for(mid) <= rfa.MAX_MESSAGES else (low, mid)
    n = low
    at_limit = rfa.render(report(long_ocr(n)))
    over = rfa.render(report(long_ocr(n + 1)))
    assert len(at_limit.messages) == rfa.MAX_MESSAGES
    assert at_limit.txt is None
    assert at_limit.txt_reason == "none"
    assert over.txt_reason == "long"
    assert over.txt is not None


def test_attach_txt_setting_adds_the_same_report_as_txt() -> None:
    rep = report(*document())
    rendered = rfa.render(rep, attach_txt=True)
    assert rendered.txt_reason == "requested"
    assert rendered.messages == rfa.render(rep).messages
    assert rendered.txt == lo.to_txt(rfa.TITLE, rfa.report_lines(rep), rfa.source_sections(rep))
    txt = rendered.txt.decode("utf-8")
    for message in rendered.messages:
        for line in plain(message).splitlines():
            assert line in txt


def test_rendering_is_deterministic() -> None:
    for build in SCENARIOS.values():
        a = rfa.render(report(*build(), detail="full"), attach_txt=True)
        b = rfa.render(report(*build(), detail="full"), attach_txt=True)
        assert a == b


# -------------------------------------------------- privacy and financial safety (static)


def test_report_writes_nothing_to_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    for build in SCENARIOS.values():
        rfa.render(report(*build(), detail="full"), attach_txt=True)
    rfa.render(report(long_ocr(400)))
    assert list(tmp_path.iterdir()) == []


REPORT_MODULES = [
    ROOT / "image_inspector" / "report" / "model.py",
    ROOT / "image_inspector" / "report" / "scores.py",
    ROOT / "image_inspector" / "report" / "layout.py",
    ROOT / "image_inspector" / "bot" / "report_fa.py",
]
ALLOWED_IMPORTS = {
    "dataclasses", "typing", "html", "collections.abc", "image_inspector.report.scores",
    "image_inspector.report.model", "image_inspector.report.layout",
    "image_inspector.report.digits", "image_inspector.bot", "image_inspector.classify.result",
    "image_inspector.ocr.result", "image_inspector.quality.result",
    "image_inspector.workers.protocol",
}  # fmt: skip


@pytest.mark.parametrize("path", REPORT_MODULES, ids=lambda p: p.name)
def test_report_code_cannot_store_send_or_post(path: Path) -> None:
    """The report engine imports no I/O, network, storage, logging or bot API: it can
    only turn results into text. Nothing in it can approve, create or post a
    transaction (and no such code exists anywhere in the project)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in {"open", "print", "exec", "eval", "__import__"}
    assert imported <= ALLOWED_IMPORTS, imported - ALLOWED_IMPORTS


def test_no_transaction_vocabulary_in_report_code() -> None:
    pattern = re.compile(r"\b(post_transaction|approve|ledger|debit|credit|payment)\w*\(", re.I)
    for path in REPORT_MODULES:
        assert not pattern.search(path.read_text(encoding="utf-8")), path.name
