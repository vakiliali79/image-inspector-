"""Persian (RTL) texts for the Phase 5 image classification.

The worker sends keys and numbers only (classify/result.py); every word the user reads
is here. Rules, as in ``messages_fa.py``: ASCII digits, ZWNJ written as ``{Z}``, nothing
echoed from user content (no OCR text, no keyword that matched).

The classification is advisory. The reply always says that the type is an automatic
estimate, that the score is a heuristic strength of evidence and not an exact
probability, and that it is not proof or approval of anything (PHASE_5.md §7).
"""

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from image_inspector.classify.result import ClassificationResult

Z: Final[str] = chr(0x200C)

NAME: Final[dict[str, str]] = {
    "document": "سند / گواهی",
    "invoice_receipt": "فاکتور / رسید",
    "screenshot": f"تصویر صفحه{Z}نمایش (اسکرین{Z}شات)",
    "poster": "پوستر / آگهی",
    "handwriting": f"دست{Z}نوشته",
    "chart_table": "نمودار / جدول",
    "photo": "عکس طبیعی",
    "unknown": "نامشخص",
}
REASON: Final[dict[str, str]] = {
    "many_text_lines": "تعداد زیادی خط متن دارد",
    "regular_text_lines": f"خط{Z}های متن منظم و هم{Z}اندازه{Z}اند",
    "document_keywords": f"واژه{Z}های رایج اسناد رسمی در متن دیده شد",
    "invoice_keywords": f"واژه{Z}های رایج فاکتور و رسید در متن دیده شد",
    "amounts": "چند عدد شبیه مبلغ در متن هست",
    "narrow_receipt_shape": "شکل باریک و بلند، مانند رسید فروشگاهی",
    "flat_ui_colours": f"رنگ{Z}های یکدست و بدون نویز دوربین، مانند صفحهٔ نمایش",
    "screen_shape": "نسبت ابعاد مانند صفحهٔ گوشی یا نمایشگر",
    "large_headline": "عنوان با حروف بسیار درشت",
    "few_short_lines": "متن کم و کوتاه",
    "colourful": f"رنگ{Z}های زیاد و پررنگ",
    "ruled_grid": f"خطوط افقی و عمودی جدول{Z}مانند",
    "chart_axes": "محورهای نمودار",
    "colour_blocks": f"بخش{Z}های رنگی یکدست",
    "irregular_ink_rows": f"ردیف{Z}های جوهر نامنظم",
    "unrecognised_ink": f"نوشته{Z}ای که با متن چاپی خوانده نشد",
    "no_text": "متنی در تصویر دیده نشد",
    "natural_texture": f"بافت و رنگ{Z}های طبیعی مانند عکس دوربین",
    "blank_image": "تصویر تقریباً خالی است",
    "low_evidence": f"نشانه{Z}های کافی برای هیچ نوعی دیده نشد",
    "close_candidates": f"نشانه{Z}های دو نوع به هم نزدیک بود",
}
NOTE: Final[str] = (
    f"این تشخیص خودکار و تقریبی است؛ امتیاز، قدرت نشانه{Z}ها را نشان می{Z}دهد و "
    f"احتمال دقیق نیست. نوع تصویر هیچ تراکنش یا سندی را تأیید یا ثبت نمی{Z}کند."
)


def _percent(value: float) -> int:
    return round(value * 100)


def classification_section(result: "ClassificationResult | None") -> list[str]:
    """The classification part of the reply (no trailing blank line)."""
    if result is None:
        return ["ℹ️ تشخیص نوع تصویر در این نسخه غیرفعال است."]
    if result.status == "failed":
        return [
            "⚠️ تشخیص نوع این تصویر انجام نشد. این خطا روی استخراج متن و تحلیل کیفیت اثری ندارد."
        ]
    lines: list[str] = []
    if result.label == "unknown":
        lines.append(f"🏷 نوع تصویر: {NAME['unknown']}")
        if result.reasons:
            lines.append(f"• علت: {REASON[result.reasons[0]]}.")
        if result.alternatives:
            names = "، ".join(NAME[a] for a in result.alternatives)
            lines.append(f"• نزدیک{Z}ترین گزینه{Z}ها: {names}")
    else:
        lines.append(
            f"🏷 نوع تصویر (تخمینی): {NAME[result.label]} — "
            f"امتیاز {_percent(result.confidence)} از 100"
        )
        if result.reasons:
            why = "؛ ".join(REASON[r] for r in result.reasons)
            lines.append(f"• نشانه{Z}ها: {why}.")
        if result.alternatives:
            alts = "، ".join(
                f"{NAME[a]} ({_percent(result.scores[a])})" for a in result.alternatives
            )
            lines.append(f"• گزینه{Z}های نزدیک: {alts}")
    lines.append(f"ℹ️ {NOTE}")
    return lines
