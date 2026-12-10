"""Persian rendering of the DeepSeek answer (docs/phases/DEEPSEEK_MIGRATION.md).

The answer is free Persian text written by the model about an untrusted image. It is
shown as it is: no template, no parsing, no digit rewriting (``raw`` lines), so the
values appear exactly as the model read them. Only bidi controls are removed, so that
the text can never reorder the surrounding message, and HTML is escaped by
``report/layout.py``, which also splits long answers safely at Telegram's message limit.
Every report ends with the financial-safety disclaimer. Nothing is verified here.
"""

from dataclasses import dataclass
from typing import Final, Literal

from image_inspector.report.layout import Line, split_messages, to_txt
from image_inspector.vision.client import VisionResult

Z: Final[str] = chr(0x200C)  # zero-width non-joiner (never literal in source)

TXT_NAME: Final[str] = "image-report.txt"
TXT_CAPTION: Final[str] = "📄 گزارش کامل (متن)"
TITLE: Final[str] = "🧾 نتیجهٔ تحلیل تصویر (پردازشگر تصویر)"
# More messages than this are not sent; the full answer then comes as a .txt file.
MAX_MESSAGES: Final[int] = 8

_BIDI_CONTROLS: Final[dict[int, None]] = dict.fromkeys(
    [0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)]
)

TRUNCATED: Final[str] = (
    f"✂️ پاسخ سرویس به سقف طول مجاز رسید و ممکن است کامل نباشد؛ "
    f"بخش{Z}های پایانی تصویر شاید گزارش نشده باشند."
)
TOO_LONG: Final[str] = f"📄 ادامهٔ پاسخ در فایل متنی پیوست{Z}شده آمده است."
DISCLAIMER: Final[str] = (
    f"⚠️ این اطلاعات توسط هوش مصنوعی از تصویر خوانده شده و تأییدنشده است. "
    f"این گزارش به معنای تأیید واریز، اصالت رسید، تسویه یا مجوز پرداخت نیست "
    f"و هیچ تراکنشی ثبت یا موجودی{Z}ای تغییر داده نمی{Z}شود؛ "
    f"پیش از هر اقدام، اطلاعات را با بانک یا حساب خود تطبیق دهید."
)


def clean(text: str) -> str:
    """Untrusted model text for display: bidi controls removed, other text kept."""
    return text.translate(_BIDI_CONTROLS)


def section1_lines(result: VisionResult) -> list[Line]:
    """Section 1: the pass-1 text. The stored text is byte-exact (Plan §3.3); trimming
    and bidi removal here act on a copy, for display only."""
    lines = [Line(TITLE, "heading"), Line("")]
    lines += [Line(clean(row).rstrip(), "raw") for row in result.text.strip().splitlines()]
    if result.truncated:
        lines += [Line(""), Line(TRUNCATED)]
    return lines


def _tail(usage: list[str] | None) -> list[Line]:
    lines: list[Line] = []
    if usage:
        # Per-request usage block (Plan §9.4, Q4); our own fixed text, never model output.
        lines += [Line("")] + [Line(text) for text in usage]
    return [*lines, Line(""), Line(DISCLAIMER)]


def render_lines(result: VisionResult, usage: list[str] | None = None) -> list[Line]:
    return section1_lines(result) + _tail(usage)


@dataclass(frozen=True, slots=True)
class Rendered:
    messages: list[str]
    attachments: list[tuple[str, bytes]]
    txt_reason: Literal["none", "long", "requested"]


def _cap(lines: list[Line], tail: list[Line]) -> tuple[list[str], bool]:
    messages = split_messages(lines)
    if len(messages) <= MAX_MESSAGES:
        return messages, False
    end = split_messages(tail)
    return messages[: MAX_MESSAGES - len(end)] + end, True


def render(result: VisionResult, *, attach_txt: bool, usage: list[str] | None = None) -> Rendered:
    """HTML messages (each within Telegram's limit) and an optional .txt attachment."""
    lines = render_lines(result, usage)
    messages, long = _cap(lines, [Line(TOO_LONG), Line(""), Line(DISCLAIMER)])
    reason: Literal["none", "long", "requested"] = (
        "long" if long else "requested" if attach_txt else "none"
    )
    attachments: list[tuple[str, bytes]] = []
    if reason != "none":
        attachments = [(TXT_NAME, to_txt("گزارش تحلیل تصویر (تأییدنشده)", lines))]
    return Rendered(messages, attachments, reason)


def render_section1(result: VisionResult) -> list[str]:
    """Section 1 sent at once when pass 2 follows (Q3): no usage and no disclaimer yet;
    they come at the very end, after Section 2. Above the message cap the rest is in the
    .txt file sent with Section 2."""
    messages, _ = _cap(section1_lines(result), [Line(TOO_LONG)])
    return messages


def render_section2(
    result: VisionResult,
    section2: list[Line],
    *,
    attach_txt: bool,
    usage: list[str] | None = None,
) -> Rendered:
    """Section 2 at the end, then the usage block and the disclaimer (Plan §3.3). The
    .txt attachment, when sent, holds both sections clearly separated."""
    lines = section2 + _tail(usage)
    messages, long = _cap(lines, [Line(TOO_LONG), *_tail(usage)])
    section1_long = len(split_messages(section1_lines(result))) > MAX_MESSAGES - 1
    reason: Literal["none", "long", "requested"] = (
        "long" if (long or section1_long) else "requested" if attach_txt else "none"
    )
    attachments: list[tuple[str, bytes]] = []
    if reason != "none":
        everything = [*section1_lines(result), Line(""), Line("— — —"), Line(""), *lines]
        attachments = [(TXT_NAME, to_txt("گزارش تحلیل تصویر (تأییدنشده)", everything))]
    return Rendered(messages, attachments, reason)
