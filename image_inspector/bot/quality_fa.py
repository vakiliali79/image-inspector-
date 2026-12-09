"""Persian (RTL) texts for the Phase 4 image quality report.

The worker sends keys and numbers only (quality/result.py); every word the user reads is
here. Rules, as in ``messages_fa.py``: ASCII digits, ZWNJ written as ``{Z}``, nothing
echoed from user content. Mobile-first: one short block per issue, positions described
in words ("top right"), not pixel boxes.

A ``possible`` issue is always worded as an uncertain indication ("probably", "signs
of"), never as a finding. Confidence is shown as a heuristic score, and the report says
once that it is not an exact probability.
"""

from typing import TYPE_CHECKING, Final

from image_inspector.quality.result import CHECKS

if TYPE_CHECKING:
    from image_inspector.quality.result import Box, QualityIssue, QualityResult

Z: Final[str] = chr(0x200C)
MAX_SHOWN: Final[int] = 6  # issues listed in full; the rest are counted

SEVERITY: Final[dict[str, str]] = {
    "low": "کم",
    "medium": "متوسط",
    "high": "زیاد",
    "critical": "بحرانی",
}
SEVERITY_ICON: Final[dict[str, str]] = {
    "low": "🟡",
    "medium": "🟠",
    "high": "🔴",
    "critical": "⛔",
}
TITLE: Final[dict[str, str]] = {
    "blank_image": "تصویر خالی",
    "blur": "تاری تصویر",
    "underexposed": "تصویر بیش از حد تاریک",
    "overexposed": "تصویر بیش از حد روشن",
    "low_contrast": "کنتراست پایین",
    "low_resolution": "وضوح (رزولوشن) پایین",
    "small_text": "متن بسیار ریز",
    "rotated": "تصویر چرخیده",
    "skewed": "کج بودن تصویر",
    "glare": "بازتاب نور (براقی)",
    "text_cut_at_edge": "بریده شدن متن در لبهٔ تصویر",
    "document_edge_cut": "بیرون ماندن بخشی از سند از کادر",
    "jpeg_low_quality": f"فشرده{Z}سازی شدید JPEG",
}
CHECK_NAME: Final[dict[str, str]] = {
    "content": "محتوا",
    "blur": "تاری",
    "exposure": "نوردهی",
    "contrast": "کنتراست",
    "resolution": "وضوح",
    "rotation": "چرخش",
    "skew": "کجی",
    "glare": "بازتاب نور",
    "cropping": f"بریدگی لبه{Z}ها",
    "jpeg": f"فشرده{Z}سازی",
}
NOT_APPLICABLE: Final[dict[str, str]] = {
    "blank": "تصویر خالی است",
    "no_ocr": f"متن خوانده{Z}شده در دسترس نیست",
    "no_text": "متنی پیدا نشد",
    "orientation_unknown": "جهت متن با اطمینان تشخیص داده نشد",
    "not_text_like": "تصویر شبیه متن یا سند نیست",
    "white_background": f"زمینهٔ سفید اجازهٔ تشخیص نمی{Z}دهد",
    "not_jpeg": "تصویر JPEG نیست",
}
SUGGESTION: Final[dict[str, str]] = {
    "blank_image": "مطمئن شوید سند در کادر است و دوباره عکس بگیرید.",
    "blur": "گوشی را ثابت نگه دارید، روی متن ضربه بزنید تا فوکوس شود و دوباره عکس بگیرید.",
    "underexposed": "در نور بیشتر عکس بگیرید یا چراغ را روشن کنید؛ از سایه روی سند پرهیز کنید.",
    "overexposed": "نور مستقیم یا فلاش را کم کنید و دوباره عکس بگیرید.",
    "low_contrast": "سند را روی زمینهٔ ساده و در نور یکنواخت قرار دهید و دوباره عکس بگیرید.",
    "low_resolution": f"تصویر را «به{Z}صورت فایل» بفرستید یا از فاصلهٔ نزدیک{Z}تر عکس بگیرید.",
    "small_text": (
        f"نزدیک{Z}تر شوید تا متن بزرگ{Z}تر دیده شود، یا تصویر را «به{Z}صورت فایل» بفرستید."
    ),
    "rotated": "این بار خودکار اصلاح شد؛ بهتر است تصویر را صاف و در جهت درست بفرستید.",
    "skewed": "گوشی را موازی با سند نگه دارید تا خطوط متن افقی باشند.",
    "glare": "زاویهٔ گوشی را کمی تغییر دهید یا فلاش را خاموش کنید تا بازتاب روی متن نیفتد.",
    "text_cut_at_edge": f"کمی عقب بروید تا همهٔ متن با کمی فاصله از لبه{Z}ها در کادر باشد.",
    "document_edge_cut": "کل سند، با هر چهار لبه، را در کادر قرار دهید.",
    "jpeg_low_quality": f"تصویر اصلی را «به{Z}صورت فایل» بفرستید، نه نسخهٔ فشرده یا اسکرین{Z}شات.",
}
SIDE: Final[dict[str, str]] = {"left": "چپ", "right": "راست", "top": "بالا", "bottom": "پایین"}


def _num(value: float) -> str:
    """ASCII digits, no trailing ``.0``."""
    rounded = round(value, 1)
    return str(int(rounded)) if rounded == int(rounded) else str(rounded)


def _explanation(issue: "QualityIssue", detected: bool) -> str:
    m = issue.metrics
    key = issue.explanation
    sure = "" if detected else f"نشانه{Z}هایی دیده شد که "
    if key == "blank_image":
        return f"در تصویر تقریباً هیچ جزئیات یا متنی دیده نمی{Z}شود."
    if key in ("blur", "blur_text"):
        where = "متن" if key == "blur_text" else "تصویر"
        if detected:
            return f"لبه{Z}های {where} نرم و مات است؛ ممکن است حروف و ارقام اشتباه خوانده شوند."
        return f"{sure}{where} ممکن است کمی تار باشد؛ این تشخیص قطعی نیست."
    if key == "underexposed":
        return f"روشنایی تصویر کم است (میانگین {_num(m.get('mean', 0))} از 255)."
    if key == "overexposed":
        return f"بخش{Z}های روشن تصویر سفید شده{Z}اند و ممکن است جزئیات کم{Z}رنگ از بین رفته باشد."
    if key == "low_contrast":
        return f"اختلاف روشنایی متن و زمینه کم است و متن کم{Z}رنگ دیده می{Z}شود."
    if key == "low_resolution":
        return f"ضلع کوچک تصویر فقط {_num(m.get('short_side', 0))} پیکسل است."
    if key == "small_text":
        return (
            f"ارتفاع خطوط متن حدود {_num(m.get('text_line_height', 0))} پیکسل است؛ "
            f"برای خواندن مطمئن، متن بزرگ{Z}تری لازم است."
        )
    if key.startswith("rotated"):
        degrees = _num(m.get("degrees", 0))
        if detected:
            return f"تصویر {degrees} درجه چرخیده بود و پیش از خواندن صاف شد."
        return f"{sure}تصویر {degrees} درجه چرخیده باشد؛ این تشخیص قطعی نیست."
    if key == "skewed":
        angle = abs(m.get("angle", 0))
        if detected:
            return f"خطوط متن حدود {_num(angle)} درجه کج هستند."
        return f"{sure}خطوط متن حدود {_num(angle)} درجه کج باشند؛ این تشخیص قطعی نیست."
    if key in ("glare", "glare_text"):
        on = "روی متن" if key == "glare_text" else "روی سند"
        if detected:
            return f"بخشی از تصویر {on} به{Z}دلیل بازتاب نور کاملاً سفید شده است."
        return f"{sure}نور {on} بازتاب کرده باشد؛ ممکن است فقط بخش سفید سند باشد."
    if key == "text_cut_at_edge":
        if detected:
            return "متن تا لبهٔ تصویر ادامه دارد و بخشی از آن بریده شده است."
        return f"{sure}متن به لبهٔ تصویر چسبیده است؛ ممکن است بخشی از آن بیرون مانده باشد."
    if key == "document_edge_cut":
        if detected:
            return "لبهٔ سند و متن آن از کادر بیرون رفته است."
        return f"{sure}لبهٔ سند از کادر بیرون رفته باشد؛ این تشخیص قطعی نیست."
    if key == "jpeg_low_quality":
        return (
            f"تصویر با کیفیت پایین (حدود {_num(m.get('quality', 0))} از 100) فشرده شده است "
            f"و ممکن است جزئیات ریز از بین رفته باشد."
        )
    return ""  # unreachable: result.EXPLANATIONS lists exactly the keys above


def position(box: "Box", width: int, height: int) -> str:
    """A box's position in words (thirds of the image), e.g. ``بالا، راست``."""
    cx = (box[0] + box[2]) / 2 / max(1, width)
    cy = (box[1] + box[3]) / 2 / max(1, height)
    row = "بالا" if cy < 1 / 3 else ("پایین" if cy > 2 / 3 else "وسط")
    col = "چپ" if cx < 1 / 3 else ("راست" if cx > 2 / 3 else "وسط")
    if row == col == "وسط":
        return "وسط"
    return f"{row}، {col}" if row != "وسط" and col != "وسط" else (row if col == "وسط" else col)


def _edge_side(box: "Box", width: int, height: int) -> str | None:
    """The image side a cropping region lies against; if it touches several, the one it
    runs along the furthest (a cut-off text row lies along the bottom, not the left)."""
    span_x, span_y = box[2] - box[0], box[3] - box[1]
    touching = {
        "left": (box[0] == 0, span_y),
        "right": (box[2] == width, span_y),
        "top": (box[1] == 0, span_x),
        "bottom": (box[3] == height, span_x),
    }
    sides = [(length, side) for side, (touches, length) in touching.items() if touches]
    return max(sides)[1] if sides else None


def _where(issue: "QualityIssue", width: int, height: int) -> str | None:
    if not issue.regions:
        return None
    if issue.check == "cropping":
        sides: list[str] = []
        for box in issue.regions:
            side = _edge_side(box, width, height)
            name = SIDE[side] if side is not None else position(box, width, height)
            if name not in sides:
                sides.append(name)
        return f"لبهٔ {' و '.join(sides)}"
    places: list[str] = []
    for box in issue.regions:
        place = position(box, width, height)
        if place not in places:
            places.append(place)
    return "، ".join(places[:3]) if len(places) <= 3 else f"{len(places)} ناحیه"


def issue_block(issue: "QualityIssue", width: int, height: int) -> list[str]:
    detected = issue.status == "detected"
    title = TITLE[issue.type] if detected else f"احتمال {TITLE[issue.type]}"
    lines = [
        f"{SEVERITY_ICON[issue.severity]} {title}",
        f"   شدت: {SEVERITY[issue.severity]} | اطمینان: {round(issue.confidence * 100)}%"
        + ("" if detected else " | قطعی نیست"),
    ]
    explanation = _explanation(issue, detected)
    if explanation:
        lines.append(f"   {explanation}")
    where = _where(issue, width, height)
    if where:
        lines.append(f"   محدوده: {where}")
    lines.append(f"   👈 {SUGGESTION[issue.type]}")
    return lines


def quality_section(quality: "QualityResult | None") -> list[str]:
    """The quality part of the reply (no trailing blank line)."""
    if quality is None:
        return ["ℹ️ تحلیل کیفیت تصویر در این نسخه غیرفعال است."]
    if quality.status == "failed":
        return [
            "⚠️ تحلیل کیفیت این تصویر انجام نشد. این خطا روی استخراج متن اثری ندارد.",
        ]
    w, h = quality.image_width, quality.image_height
    skipped = [
        f"{CHECK_NAME[c.check]} ({NOT_APPLICABLE[c.reason]})"
        for c in quality.checks
        if c.outcome == "not_applicable" and c.reason is not None and c.check in CHECK_NAME
    ]
    lines: list[str] = []
    if not quality.issues:
        lines.append("🟢 کیفیت تصویر: مشکلی تشخیص داده نشد.")
    else:
        detected = sum(1 for i in quality.issues if i.status == "detected")
        possible = len(quality.issues) - detected
        summary = f"🖼 کیفیت تصویر: {detected} مشکل"
        if possible:
            summary += f" و {possible} مورد احتمالی"
        lines.append(summary)
        for issue in quality.issues[:MAX_SHOWN]:
            lines.append("")
            lines.extend(issue_block(issue, w, h))
        hidden = len(quality.issues) - MAX_SHOWN
        if hidden > 0:
            lines.append("")
            lines.append(f"… و {hidden} مورد کم{Z}اهمیت{Z}تر دیگر.")
    if skipped:
        lines.append("")
        lines.append(f"• بررسی نشد: {'؛ '.join(skipped)}.")
    if quality.issues:
        lines.append("• درصد اطمینان تخمینی است، نه احتمال دقیق.")
    return lines


assert set(CHECK_NAME) == set(CHECKS)  # noqa: S101 - import-time consistency check
