"""Persian Section 2 of the Telegram report (Plan §3.3).

Presentation only: every function here works on copies and nothing is written back. All
model text is untrusted: bidi controls are removed (``vision_fa.clean``) and HTML is
escaped by ``report/layout.py``. Values are shown exactly as pass 2 returned them, next
to the validation findings; nothing is corrected here. The usage block and the
financial-safety disclaimer always come last.
"""

from collections.abc import Callable
from typing import Final

from image_inspector.report.layout import Line
from image_inspector.review.schema import ReviewOutput
from image_inspector.review.validate import Validation

Z: Final[str] = chr(0x200C)

HEADING: Final[str] = "🧠 نتیجه بازبینی و اصلاح هوشمند"
IN_PROGRESS: Final[str] = "⏳ در حال بازبینی و اصلاح هوشمند…"
FAILED: Final[str] = "⚠️ بازبینی و اصلاح هوشمند انجام نشد؛ نتیجهٔ بالا همان استخراج اولیه است."
CORRECTED: Final[str] = f"• متن اصلاح{Z}شده:"
CORRECTIONS: Final[str] = "• اصلاحات املایی و اصطلاحی:"
SUMMARY: Final[str] = f"• خلاصهٔ طبقه{Z}بندی:"
UNCERTAIN: Final[str] = "• موارد مبهم:"
SUSPICIOUS: Final[str] = "• اعداد مشکوک نیازمند بررسی دستی:"
MANUAL_REVIEW: Final[str] = "🔎 این تصویر نیازمند بررسی دستی است."
NONE: Final[str] = "ندارد"
NO_RECORDS: Final[str] = "هیچ رسید، تراکنش، کارت یا حسابی شناسایی نشد."

KIND_LABELS: Final[dict[str, str]] = {
    "receipt": "رسید",
    "transaction": "تراکنش",
    "card": "کارت",
    "account": "حساب/شبا",
}
VALUE_LABELS: Final[dict[str, dict[str, str]]] = {
    "receipt_category": {
        "card_to_card": "کارت به کارت", "paya": "پایا", "satna": "ساتنا", "pol": "پل",
        "deposit": "واریز", "withdrawal": "برداشت", "bill_payment": "پرداخت قبض",
        "purchase": "خرید/پرداخت", "other": "سایر", "unknown": "نامشخص",
    },
    "transaction_type": {
        "incoming_transfer": "انتقال ورودی", "outgoing_transfer": "انتقال خروجی",
        "deposit": "واریز", "withdrawal": "برداشت", "card_to_card": "کارت به کارت",
        "purchase": "خرید", "bill_payment": "پرداخت قبض", "fee": "کارمزد",
        "other": "سایر", "unknown": "نامشخص",
    },
    "card_role": {
        "source": "کارت مبدأ", "destination": "کارت مقصد", "standalone": "کارت مستقل",
        "unknown": "نقش نامشخص",
    },
    "account_role": {
        "source": "مبدأ", "destination": "مقصد", "standalone": "مستقل", "unknown": "نقش نامشخص",
    },
    "account_kind": {"account_number": "شمارهٔ حساب", "iban": "شبا"},
    "card_visibility": {"full": "کامل", "partial": "ناقص", "masked": f"پوشیده{Z}شده"},
    "account_visibility": {"full": "کامل", "partial": "ناقص", "masked": f"پوشیده{Z}شده"},
}  # fmt: skip
FINDING_LABELS: Final[dict[str, str]] = {
    "digit_changed": "عدد تازه یا تغییرکرده نسبت به استخراج اولیه",
    "not_in_pass1": "در استخراج اولیه نیامده است",
    "mask_changed": "پوشش ارقام حذف شده است",
    "code_changed": "کد تازه یا تغییرکرده",
    "luhn_fail": "رقم کنترل شمارهٔ کارت معتبر نیست",
    "iban_fail": "رقم کنترل شبا معتبر نیست",
    "digit_count": "تعداد ارقام نادرست است",
    "direction_without_evidence": "جهت تراکنش بدون شاهد دیداری؛ نامشخص در نظر گرفته شد",
    "role_without_evidence": "نقش مبدأ/مقصد بدون شاهد دیداری؛ نامشخص در نظر گرفته شد",
}
REASON_LABELS: Final[dict[str, str]] = {
    "api_timeout": "پایان مهلت پاسخ پردازشگر تصویر",
    "api_rate_limit": "محدودیت تعداد درخواست پردازشگر تصویر",
    "api_network": "خطای شبکه",
    "api_unavailable": "در دسترس نبودن پردازشگر تصویر",
    "api_refused": "رد درخواست توسط پردازشگر تصویر",
    "api_bad_response": "پاسخ نامعتبر یا ناقص",
    "api_auth": "خطای دسترسی به پردازشگر تصویر",
    "api_balance": "کمبود اعتبار حساب پردازشگر تصویر",
    "api_not_configured": "پیکربندی نشدن پردازشگر تصویر",
    "cancelled": "لغو به درخواست شما",
    "limit": "رسیدن به سقف مصرف",
}


def label(dimension: str, value: str) -> str:
    return VALUE_LABELS.get(dimension, {}).get(value, value)


def effective(review: ReviewOutput, check: Validation, ordinal: int, dim: str) -> str:
    record = review.records[ordinal]
    return check.overrides.get((ordinal, dim), record.classification.get(dim, "unknown"))


def _summary(review: ReviewOutput, check: Validation) -> list[str]:
    if not review.records:
        return [NO_RECORDS]
    out = []
    for r in review.records:
        dims = [d for d in r.classification if not d.endswith("_visibility")]
        parts = [label(d, effective(review, check, r.ordinal, d)) for d in dims]
        visibility = next((d for d in r.classification if d.endswith("_visibility")), None)
        if visibility:
            parts.append(label(visibility, r.classification[visibility]))
        out.append(f"  - {KIND_LABELS[r.kind]} {r.ordinal + 1}: {'، '.join(parts)}")
    return out


def section2_lines(
    review: ReviewOutput, check: Validation, clean: Callable[[str], str]
) -> list[Line]:
    lines = [Line(HEADING, "heading"), Line("")]
    lines.append(Line(CORRECTED))
    text = clean(review.corrected_text).strip()
    lines += [Line(clean(row).rstrip(), "raw") for row in text.splitlines()] or [Line(NONE)]
    lines.append(Line(""))
    lines.append(Line(CORRECTIONS))
    if review.corrections:
        lines += [
            Line(f"  - {clean(c.original)} ← {clean(c.corrected)}", "raw")
            for c in review.corrections
        ]
    else:
        lines.append(Line(f"  {NONE}"))
    lines.append(Line(""))
    lines.append(Line(SUMMARY))
    lines += [Line(s) for s in _summary(review, check)]
    lines.append(Line(""))
    lines.append(Line(UNCERTAIN))
    uncertain = [clean(u) for u in review.uncertain]
    uncertain += [
        f"{KIND_LABELS[review.records[f.record].kind]} {f.record + 1}: {FINDING_LABELS[f.kind]}"
        for f in check.findings
        if f.record is not None and f.value is None and f.kind in FINDING_LABELS
    ]
    lines += [Line(f"  - {u}", "raw") for u in uncertain] or [Line(f"  {NONE}")]
    lines.append(Line(""))
    lines.append(Line(SUSPICIOUS))
    suspicious = [f"{clean(s.value)}: {clean(s.reason)}".rstrip(": ") for s in review.suspicious]
    suspicious += [
        f"{f.value} ({FINDING_LABELS[f.kind]})" for f in check.findings if f.value is not None
    ]
    lines += [Line(f"  - {s}", "raw") for s in dict.fromkeys(suspicious)] or [Line(f"  {NONE}")]
    if check.manual_review:
        lines += [Line(""), Line(MANUAL_REVIEW)]
    return lines


def failure_lines(reason: str) -> list[Line]:
    text = REASON_LABELS.get(reason, REASON_LABELS["api_unavailable"])
    return [Line(HEADING, "heading"), Line(""), Line(FAILED), Line(f"علت: {text}"),
            Line(MANUAL_REVIEW)]  # fmt: skip
