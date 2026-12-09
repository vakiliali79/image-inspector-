"""Persian rendering of a DeepSeek extraction (docs/phases/DEEPSEEK_MIGRATION.md).

The extraction is model output about an untrusted image: every string is treated as
data. Bidi controls are removed so that a value can never reorder the message; HTML is
escaped by ``report/layout.py``. Each value is shown as its ASCII-normalised form, and,
when that differs, the text exactly as the model read it from the image (a ``raw``
line, no digit pass). Nothing is corrected, completed or verified here.
"""

import json
from dataclasses import dataclass
from typing import Final, Literal

from image_inspector.report.layout import Line, split_messages, to_txt
from image_inspector.vision.schema import (
    Card,
    ExtractedField,
    Extraction,
    Processed,
    Transaction,
)

Z: Final[str] = chr(0x200C)  # zero-width non-joiner (never literal in source)

JSON_NAME: Final[str] = "image-report.json"
TXT_NAME: Final[str] = "image-report.txt"
TXT_CAPTION: Final[str] = f"📄 گزارش کامل (متن) و داده{Z}های ساخت{Z}یافته"
LOW_CONFIDENCE: Final[float] = 0.6
# Telegram allows 4096 UTF-16 units per message; above this many messages, the full
# visible text goes only into the attachment.
MAX_MESSAGES: Final[int] = 4

_BIDI_CONTROLS: Final[dict[int, None]] = dict.fromkeys(
    [0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)]
)

DISCLAIMER: Final[str] = (
    "⚠️ این اطلاعات توسط هوش مصنوعی از تصویر خوانده شده و تأییدنشده است. "
    "این گزارش به معنای تأیید واریز، اصالت رسید، تسویه یا مجوز پرداخت نیست؛ "
    "پیش از هر اقدام، اطلاعات را با بانک یا حساب خود تطبیق دهید."
)

IMAGE_TYPES: Final[dict[str, str]] = {
    "bank_receipt": "رسید بانکی",
    "bank_card": "کارت بانکی",
    "payment_screenshot": f"اسکرین{Z}شات پرداخت",
    "other": "سایر",
    "unknown": "نامشخص",
}
READABILITY: Final[dict[str, str]] = {
    "good": "خوب",
    "fair": "متوسط",
    "poor": "ضعیف",
    "unknown": "نامشخص",
}
STATUS_MARKS: Final[dict[str, str]] = {
    "partial": "(ناقص)",
    "masked": f"(بخشی از آن پوشیده/ستاره{Z}دار است)",
    "unreadable": "ناخوانا",
}
TRANSACTION_LABELS: Final[dict[str, str]] = {
    "transaction_type": "نوع تراکنش",
    "status_text": f"وضعیت درج{Z}شده",
    "amount": "مبلغ",
    "currency": "واحد پول",
    "date": "تاریخ",
    "time": "ساعت",
    "tracking_number": "شمارهٔ پیگیری",
    "reference_number": "شمارهٔ مرجع",
    "sender_name": "فرستنده",
    "recipient_name": "گیرنده",
    "source_card_number": "کارت مبدأ",
    "destination_card_number": "کارت مقصد",
    "source_account_number": "حساب مبدأ",
    "destination_account_number": "حساب مقصد",
    "source_sheba": "شبای مبدأ",
    "destination_sheba": "شبای مقصد",
    "destination_bank": "بانک مقصد",
    "description": "توضیحات",
}
CARD_LABELS: Final[dict[str, str]] = {
    "card_number": "شمارهٔ کارت",
    "cardholder_name": "نام دارنده",
    "bank_name": "بانک",
    "expiry": "تاریخ انقضا",
    "account_number": "شمارهٔ حساب",
    "sheba": "شبا",
}
FIELD_LABELS: Final[dict[str, str]] = {
    "bank_name": "بانک",
    **TRANSACTION_LABELS,
    **CARD_LABELS,
}


def clean(text: str) -> str:
    """Untrusted model text for display: bidi controls removed, other text kept."""
    return text.translate(_BIDI_CONTROLS)


def _label(name: str) -> str:
    return FIELD_LABELS.get(name, name)


def _is_low(item: ExtractedField) -> bool:
    return item.confidence is not None and item.confidence < LOW_CONFIDENCE


def field_lines(label: str, item: ExtractedField) -> list[Line]:
    """Lines for one field; nothing for an absent field."""
    if item.status == "absent":
        return []
    if item.status == "unreadable" or not item.raw:
        return [Line(f"• {label}: {STATUS_MARKS['unreadable']}")]
    raw = clean(item.raw)
    value = clean(item.normalized) if item.normalized else raw
    mark = STATUS_MARKS.get(item.status, "")
    low = " (اطمینان کم)" if _is_low(item) else ""
    lines = [Line(f"• {label}: {value} {mark}{low}".rstrip())]
    if value != raw:
        lines.append(Line(f"   متن اصلی: {raw}", "raw"))
    return lines


def _section(title: str, fields: dict[str, str], record: Transaction | Card) -> list[Line]:
    body: list[Line] = []
    for name, label in fields.items():
        body.extend(field_lines(label, getattr(record, name)))
    return [Line(title, "heading"), *body] if body else []


def _uncertain(extraction: Extraction) -> list[str]:
    names: list[str] = []
    records: list[tuple[str, ExtractedField]] = [("bank_name", extraction.bank_name)]
    if extraction.transaction is not None:
        records += [(n, getattr(extraction.transaction, n)) for n in TRANSACTION_LABELS]
    if extraction.card is not None:
        records += [(n, getattr(extraction.card, n)) for n in CARD_LABELS]
    for name, item in records:
        if item.status in ("partial", "unreadable") or _is_low(item):
            names.append(_label(name))
    names += [clean(n) for n in extraction.uncertain_fields]
    return list(dict.fromkeys(n for n in names if n.strip()))


def render_lines(
    processed: Processed, *, detail: Literal["short", "full"], list_uncertain: bool
) -> list[Line]:
    ex = processed.extraction
    lines: list[Line] = [
        Line("🧾 نتیجهٔ تحلیل تصویر (DeepSeek)", "heading"),
        Line(f"• نوع تصویر: {IMAGE_TYPES.get(ex.image_type, IMAGE_TYPES['unknown'])}"),
    ]
    lines += field_lines("بانک", ex.bank_name)
    if ex.summary:
        lines.append(Line(f"• خلاصه: {clean(ex.summary)}"))
    if ex.transaction is not None:
        lines += [Line(""), *_section("💸 اطلاعات تراکنش", TRANSACTION_LABELS, ex.transaction)]
    if ex.card is not None:
        lines += [Line(""), *_section("💳 اطلاعات کارت", CARD_LABELS, ex.card)]
        if ex.card.security_code_visible:
            lines.append(
                Line(
                    f"• ⚠️ کد امنیتی (CVV2) روی تصویر دیده می{Z}شود؛ "
                    f"این کد خوانده یا نمایش داده نمی{Z}شود. تصویر را با کسی به اشتراک نگذارید."
                )
            )
    others = [o for o in ex.other_fields if o.status != "absent"]
    if others:
        lines += [Line(""), Line("📌 سایر اطلاعات", "heading")]
        for other in others:
            value = clean(other.raw) if other.raw else STATUS_MARKS["unreadable"]
            mark = STATUS_MARKS.get(other.status, "") if other.raw else ""
            lines.append(Line(f"• {clean(other.label)}: {value} {mark}".rstrip(), "raw"))
    if processed.check_failed:
        names = "، ".join(dict.fromkeys(_label(n) for n in processed.check_failed))
        lines += [
            Line(""),
            Line(
                f"❗️ رقم کنترلی این موارد معتبر نیست (احتمال خطای خواندن یا خطا در تصویر): "
                f"{names}. مقدار نمایش{Z}داده{Z}شده اصلاح نشده است."
            ),
        ]
    if list_uncertain:
        uncertain = _uncertain(ex)
        if uncertain:
            lines += [Line(""), Line("❓ موارد نامطمئن", "heading")]
            lines += [Line(f"• {name}") for name in uncertain]
    quality = ex.image_quality
    lines += [Line(""), Line(f"• خوانایی تصویر: {READABILITY.get(quality.readability, '')}")]
    if detail == "full":
        lines += [Line(f"  - {clean(issue)}") for issue in quality.issues]
        if ex.notes:
            lines.append(Line(f"• یادداشت: {clean(ex.notes)}"))
        if ex.visible_text:
            lines += [Line(""), Line(f"📝 متن قابل{Z}مشاهده", "heading")]
            lines += [Line(clean(row), "raw") for row in ex.visible_text.splitlines()]
    lines += [Line(""), Line(DISCLAIMER)]
    return lines


@dataclass(frozen=True, slots=True)
class Rendered:
    messages: list[str]
    attachments: list[tuple[str, bytes]]
    txt_reason: Literal["none", "long", "requested"]


def to_json(processed: Processed) -> bytes:
    """The internal structured result (UTF-8 JSON), as an attachment."""
    data = {
        "unverified": True,
        "extraction": processed.extraction.model_dump(mode="json"),
        "check_failed": processed.check_failed,
    }
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def render(
    processed: Processed,
    *,
    detail: Literal["short", "full"],
    list_uncertain: bool,
    attach_txt: bool,
) -> Rendered:
    lines = render_lines(processed, detail=detail, list_uncertain=list_uncertain)
    messages = split_messages(lines)
    reason: Literal["none", "long", "requested"] = "requested" if attach_txt else "none"
    if len(messages) > MAX_MESSAGES:
        reason = "long"
        short = render_lines(processed, detail="short", list_uncertain=list_uncertain)
        messages = split_messages(short)
    attachments: list[tuple[str, bytes]] = []
    if reason != "none":
        title = "گزارش تحلیل تصویر (تأییدنشده)"
        attachments = [(TXT_NAME, to_txt(title, lines)), (JSON_NAME, to_json(processed))]
    return Rendered(messages, attachments, reason)
