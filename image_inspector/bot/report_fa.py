"""Persian report renderer (Phase 6; PHASE_6.md §3).

Turns a :class:`~image_inspector.report.model.Report` into :class:`Line` objects, then
into Telegram HTML messages and, when needed, a UTF-8 ``.txt`` attachment
(``image_inspector/report/layout.py``). Rules, as in ``messages_fa.py``: ASCII digits,
ZWNJ written as ``{Z}``, nothing echoed from user content except the extracted text,
which is the presentation copy of ``text_norm``. The accepted Phase 4 and Phase 5
wording is reused unchanged (``quality_fa``, ``classify_fa``).

Nothing here is a finding the stages did not report: scores are labelled estimates,
uncertain text is marked, a stage that did not run says so, and the report states that
it approves or records nothing.

No directional marks are inserted: the choice of marks depends on the manual rendering
test on Telegram clients (TD-16), which is still open (PHASE_6.md §6).
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from image_inspector.bot import classify_fa, quality_fa
from image_inspector.report.layout import Line, split_messages, to_txt

if TYPE_CHECKING:
    from image_inspector.report.model import Report, TextLine
    from image_inspector.report.scores import Factor, Score

Z: Final[str] = chr(0x200C)
MAX_MESSAGES: Final[int] = 3  # longer reports: summary messages + the full .txt
MAX_UNCERTAIN_LISTED: Final[int] = 20
MAX_POSITIONS: Final[int] = 5
TXT_NAME: Final[str] = "image-report.txt"  # fixed: never derived from user content
TXT_CAPTION: Final[str] = "📄 گزارش کامل (UTF-8)"

# Telegram bots may upload documents up to 50 MB. OCR text is capped (Phase 3: 400
# lines, 20,000 raw characters), so a real report is a few hundred KB at most; this
# guard keeps a wide margin. Over it, the verbatim sections are left out (never cut
# part-way, which would misrepresent the raw text) and the file says so.
TXT_MAX_BYTES: Final[int] = 5 * 1024 * 1024
RULE: Final[str] = "=" * 40
SUBRULE: Final[str] = "-" * 40
NORM_TITLE: Final[str] = "Normalized OCR Text (text_norm)"
RAW_TITLE: Final[str] = "Raw OCR Text (text_raw)"
RAW_END: Final[str] = "End of Raw OCR Text (text_raw)"
NORM_NOTE: Final[str] = (
    f"متن نرمال{Z}شده و خوانا: خروجی OCR پس از قواعد N1 تا N5 (ارقام ASCII)، بدون نشانه{Z}گذاری."
)
RAW_NOTE: Final[str] = (
    f"متن خام: دقیقاً همان خروجی OCR، بدون هیچ تغییر، نرمال{Z}سازی یا اصلاح "
    f"(ارقام فارسی و نویسه{Z}های جهت{Z}دهی همان{Z}طور که خوانده شده{Z}اند)."
)
SOURCE_OMITTED: Final[str] = (
    f"بخش{Z}های «{NORM_TITLE}» و «{RAW_TITLE}» به{Z}دلیل حجم زیاد در این فایل نیامده{Z}اند."
)

UNREADABLE_MARK: Final[str] = "[ناخوانا]"
LOW_MARK: Final[str] = "(?)"
TITLE: Final[str] = "گزارش بررسی تصویر"
SAFETY: Final[str] = (
    f"🔒 این گزارش فقط برای اطلاع است. امتیازها، نوع تصویر و متن استخراج{Z}شده "
    f"هیچ تراکنش، پرداخت یا سندی را تأیید، ایجاد یا ثبت نمی{Z}کنند و دلیل یا مجوز "
    f"مالی نیستند."
)
SCORE_NOTE: Final[str] = (
    f"امتیازها تخمینی{Z}اند، نه احتمال یا دقت اندازه{Z}گیری{Z}شده. "
    f"اطمینان OCR به معنای درستی متن نیست."
)
READ_FACTOR: Final[dict[str, str]] = {
    "ocr_confidence": f"اطمینان پایین متن{Z}خوان (OCR)",
    "uncertain_lines": f"خطوط کم{Z}اطمینان",
    "unreadable": f"بخش{Z}های ناخوانا",
}
MISSING: Final[dict[str, str]] = {
    "disabled": "تحلیل کیفیت در این نسخه غیرفعال است",
    "failed": "تحلیل کیفیت این تصویر انجام نشد",
    "no_text": "متنی پیدا نشد",
    "no_ocr": "استخراج متن غیرفعال است",
}


@dataclass(frozen=True, slots=True)
class Rendered:
    messages: list[str]  # Telegram HTML
    txt: bytes | None  # UTF-8 attachment, or None
    txt_reason: str  # "none" | "long" | "requested"


def _factor(f: "Factor") -> str:
    if f.key in READ_FACTOR:
        name = READ_FACTOR[f.key]
    else:
        title = quality_fa.TITLE.get(f.key, f.key)
        name = f"احتمال {title}" if f.possible else title
    return f"{name} ({_points(f.points)} امتیاز)"


def _points(value: float) -> str:
    rounded = round(value)
    return str(max(1, rounded))


def _score_lines(label: str, score: "Score", empty: str) -> list[Line]:
    if score.value is None:
        reason = MISSING.get(score.missing or "", "")
        return [Line(f"• {label}: محاسبه نشد ({reason})")]
    lines = [Line(f"• {label}: {score.value} از 100")]
    if score.factors:
        lines.append(Line(f"   عوامل اصلی: {'، '.join(_factor(f) for f in score.factors)}"))
    else:
        lines.append(Line(f"   {empty}"))
    return lines


def _display(line: "TextLine") -> str:
    out: list[str] = []
    for part in line.parts:
        if part.kind == "unreadable":
            out.append(UNREADABLE_MARK)
        elif part.kind == "low":
            out.append(part.text + LOW_MARK)
        else:
            out.append(part.text)
    return " ".join(out)


def _positions(report: "Report") -> str:
    w, h = report.image_size
    places: list[str] = []
    for box in report.unreadable_regions:
        place = quality_fa.position(box, w, h)
        if place not in places:
            places.append(place)
    shown = "؛ ".join(places[:MAX_POSITIONS])
    return shown + ("؛ …" if len(places) > MAX_POSITIONS else "")


def _status(report: "Report") -> Line:
    if report.text_status == "found":
        return Line("✅ متن تصویر استخراج شد.")
    if report.text_status == "none":
        return Line("🔍 متنی در این تصویر شناسایی نشد.")
    return Line("ℹ️ استخراج متن غیرفعال است.")


def _scores(report: "Report") -> list[Line]:
    lines = [Line("📊 امتیازها (تخمینی)", "heading")]
    lines += _score_lines("کیفیت تصویر", report.quality_score, "مشکلی تشخیص داده نشد.")
    lines += _score_lines("خوانایی متن", report.readability_score, f"عامل کاهنده{Z}ای دیده نشد.")
    lines.append(Line(f"   {SCORE_NOTE}"))
    return lines


def _ocr_summary(report: "Report") -> list[Line]:
    s = report.ocr
    if s is None:
        return []
    lines = [Line(f"🔤 خلاصهٔ متن{Z}خوانی (OCR)", "heading")]
    if report.detail == "full":
        lines += [
            Line(f"• خطوط: {s.lines} | کلمات: {s.words}"),
            Line(
                f"• میانگین اطمینان: {round(s.mean_confidence * 100)}% | "
                f"کمترین: {round(s.min_confidence * 100)}%"
            ),
            Line(f"• خطوط کم{Z}اطمینان: {s.low_confidence_lines}"),
            Line(f"• نواحی ناخوانا: {s.unreadable_regions}"),
        ]
    else:
        lines.append(
            Line(
                f"• {s.lines} خط، {s.words} کلمه؛ میانگین اطمینان {round(s.mean_confidence * 100)}%"
            )
        )
    if s.orientation_degrees:
        lines.append(
            Line(f"• تصویر چرخیده بود و پیش از خواندن {s.orientation_degrees} درجه چرخانده شد.")
        )
    if s.truncated:
        lines.append(
            Line(f"• متن بیش از حد طولانی بود و فقط بخشی از آن خوانده و نمایش داده می{Z}شود.")
        )
    return lines


def _quality(report: "Report") -> list[Line]:
    q = report.quality
    if report.detail == "full" or q is None or q.status != "ok":
        # The accepted Phase 4 section, unchanged; its first line names the section.
        first, *rest = quality_fa.quality_section(q)
        return [Line(first, "heading"), *(Line(t) for t in rest)]
    lines = [Line("🖼 مشکلات کیفیت تصویر", "heading")]
    if not q.issues:
        return [*lines, Line("🟢 مشکلی تشخیص داده نشد.")]
    detected = sum(1 for i in q.issues if i.status == "detected")
    possible = len(q.issues) - detected
    counts = [f"{detected} مشکل"] if detected else []
    if possible:
        counts.append(f"{possible} مورد احتمالی")
    lines.append(Line(f"• {' و '.join(counts)}"))
    for issue in q.issues[: quality_fa.MAX_SHOWN]:
        icon = quality_fa.SEVERITY_ICON[issue.severity]
        title = quality_fa.TITLE[issue.type]
        severity = quality_fa.SEVERITY[issue.severity]
        if issue.status == "detected":
            lines.append(Line(f"{icon} {title} (شدت: {severity})"))
        else:
            lines.append(Line(f"{icon} احتمال {title} (شدت: {severity}، قطعی نیست)"))
    hidden = len(q.issues) - quality_fa.MAX_SHOWN
    if hidden > 0:
        lines.append(Line(f"… و {hidden} مورد کم{Z}اهمیت{Z}تر دیگر."))
    return lines


def _suggestions(report: "Report") -> list[Line]:
    q = report.quality
    if report.detail == "full" or q is None or q.status != "ok" or not q.issues:
        return []  # the full report gives each suggestion under its issue
    seen: list[str] = []
    for issue in q.issues:
        text = quality_fa.SUGGESTION[issue.type]
        if text not in seen:
            seen.append(text)
    return [Line("💡 پیشنهاد برای عکس بهتر", "heading"), *(Line(f"• {t}") for t in seen)]


def _classification(report: "Report") -> list[Line]:
    section = classify_fa.classification_section(report.classification)
    return [Line(t) for t in section]  # the section's first line names itself


def _uncertain(report: "Report") -> list[Line]:
    uncertain = [line for line in report.text if line.uncertain]
    if not uncertain and not report.unreadable_regions:
        return []
    lines = [Line(f"⚠️ بخش{Z}های نامطمئن", "heading")]
    if uncertain:
        lines.append(
            Line(
                f"• {len(uncertain)} خط دارای متن کم{Z}اطمینان یا ناخواناست؛ "
                f"در متن با {LOW_MARK} و {UNREADABLE_MARK} مشخص شده و حدس زده نشده است."
            )
        )
    if report.unreadable_regions:
        lines.append(
            Line(
                f"• محل نواحی ناخوانا ({len(report.unreadable_regions)} ناحیه): "
                f"{_positions(report)}"
            )
        )
    if report.list_uncertain and report.detail == "full" and uncertain:
        lines.append(Line("• خطوط نامطمئن:"))
        lines += [Line(_display(line), "ocr") for line in uncertain[:MAX_UNCERTAIN_LISTED]]
        if len(uncertain) > MAX_UNCERTAIN_LISTED:
            lines.append(Line(f"… و {len(uncertain) - MAX_UNCERTAIN_LISTED} خط دیگر."))
    return lines


def _facts(report: "Report") -> list[Line]:
    if not report.facts:  # shown at both detail levels, as in the Phase 5 reply
        return []
    return [Line("📎 مشخصات تصویر", "heading"), *(Line(f) for f in report.facts)]


def _text(report: "Report") -> list[Line]:
    if report.text_status != "found":
        return []
    lines = [
        Line(f"📝 متن استخراج{Z}شده", "heading"),
        Line(f"راهنما: {LOW_MARK} کم{Z}اطمینان، {UNREADABLE_MARK} خوانده نشد"),
    ]
    previous = None
    for line in report.text:
        if previous is not None and line.block != previous:
            lines.append(Line("", "ocr"))
        previous = line.block
        lines.append(Line(_display(line), "ocr"))
    return lines


def report_lines(report: "Report", *, with_text: bool = True) -> list[Line]:
    sections = [
        [_status(report)],
        _scores(report),
        _ocr_summary(report),
        _quality(report),
        _suggestions(report),
        _classification(report),
        _uncertain(report),
        _facts(report),
        [Line(SAFETY)],
    ]
    if with_text:
        sections.append(_text(report))
    lines: list[Line] = []
    for section in sections:
        if not section:
            continue
        if lines:
            lines.append(Line(""))
        lines.extend(section)
    return lines


def _count(report: "Report") -> str:
    if report.text_status == "disabled":
        return "lines: 0 (OCR did not run)"
    if not report.source:
        return "lines: 0 (no text found)"
    return f"lines: {len(report.source)}"


def source_sections(report: "Report") -> list[str]:
    """The two verbatim OCR text sections that end the TXT: ``text_norm`` first, then
    ``text_raw``. One output line per OCR line, in reading order, each exactly as the
    OCR stage produced it. These lines are written as they are (``to_txt`` ``verbatim``):
    no digit pass, no bidi stripping, no escaping, no ``(?)`` marks."""
    count = _count(report)
    return [
        "",
        RULE,
        NORM_TITLE,
        NORM_NOTE,
        count,
        SUBRULE,
        *(s.text_norm for s in report.source),
        "",
        RULE,
        RAW_TITLE,
        RAW_NOTE,
        count,
        SUBRULE,
        *(s.text_raw for s in report.source),
        RULE,
        RAW_END,
    ]


def _txt(report: "Report", full: list[Line]) -> bytes:
    data = to_txt(TITLE, full, source_sections(report))
    if len(data) <= TXT_MAX_BYTES:
        return data
    return to_txt(TITLE, [*full, Line(""), Line(SOURCE_OMITTED)])


def render(report: "Report", *, attach_txt: bool = False) -> Rendered:
    """Messages and optional TXT. A report that needs more than ``MAX_MESSAGES``
    messages is sent as summary messages (no extracted text) plus the full report as a
    ``.txt`` attachment; ``attach_txt`` (user setting) always adds the attachment. The
    TXT ends with the verbatim ``text_norm`` and ``text_raw`` sections. The Telegram
    messages are unchanged by them."""
    full = report_lines(report)
    messages = split_messages(full)
    if len(messages) > MAX_MESSAGES:
        summary = report_lines(report, with_text=False)
        summary += [
            Line(""),
            Line(
                f"📄 متن کامل و گزارش کامل به{Z}دلیل طول زیاد در فایل پیوست "
                f"«{TXT_NAME}» (UTF-8) فرستاده می{Z}شود."
            ),
        ]
        return Rendered(split_messages(summary), _txt(report, full), "long")
    if attach_txt:
        return Rendered(messages, _txt(report, full), "requested")
    return Rendered(messages, None, "none")
