"""All user-facing Persian (RTL) bot texts.

* Digits are ASCII (project rule: reports use ASCII digits, see ``report/digits.py``).
* The zero-width non-joiner (U+200C) is written as ``{Z}`` through f-strings, because
  invisible characters must never appear literally in source (Trojan Source rule).
* No text ever echoes user content (filenames, captions, message text).
* Telegram renders Persian text right-to-left automatically; no bidi control
  characters are inserted.
"""

from typing import TYPE_CHECKING, Final

from image_inspector.errors import ErrorCode

if TYPE_CHECKING:
    from image_inspector.classify.result import ClassificationResult
    from image_inspector.ocr.result import OcrLine, OcrResult
    from image_inspector.quality.result import QualityResult

Z: Final[str] = chr(0x200C)  # zero-width non-joiner (never literal in source)

FORMATS: Final[str] = "JPEG، PNG، WEBP، BMP، TIFF"


def welcome() -> str:
    return (
        "سلام! 👋\n"
        "من «بازرس تصویر» هستم. "
        f"تصویر سند، رسید یا صفحه{Z}ای را برایم بفرستید تا آن را بررسی کنم.\n\n"
        f"📎 برای بهترین نتیجه، تصویر را «به{Z}صورت فایل» بفرستید، نه به{Z}صورت عکس فشرده.\n\n"
        f"متن فارسی و انگلیسی تصویر استخراج، کیفیت تصویر بررسی و نوع تصویر "
        f"(مانند سند، رسید یا اسکرین{Z}شات) به{Z}صورت تقریبی تشخیص داده می{Z}شود.\n\n"
        "راهنما: /help   تنظیمات: /settings   آمار: /stats"
    )


def help_text(*, max_mb: int, max_megapixels: int, min_side: int, per_minute: int) -> str:
    return (
        "📖 راهنما\n\n"
        f"• قالب{Z}های پشتیبانی{Z}شده: {FORMATS} (از تصاویر چندصفحه{Z}ای فقط صفحهٔ اول).\n"
        f"• حداکثر حجم فایل: {max_mb} مگابایت.\n"
        f"• حداکثر ابعاد: {max_megapixels} مگاپیکسل؛ حداقل ضلع: {min_side} پیکسل.\n"
        f"• حداکثر {per_minute} تصویر در دقیقه و هر بار فقط یک تصویر در حال پردازش.\n\n"
        "💡 نکته برای عکس بهتر: نور کافی، بدون لرزش، کاغذ صاف و کامل در کادر.\n\n"
        "🔒 حریم خصوصی:\n"
        f"• تصویر فقط موقتاً روی سرور نگه داشته و بلافاصله پس از پردازش حذف می{Z}شود.\n"
        f"• محتوای تصویر، متن پیام و نام فایل ذخیره نمی{Z}شود.\n"
        f"• فقط تنظیمات و شمارنده{Z}های آماری با یک شناسهٔ مستعار (نه شناسهٔ تلگرام) "
        f"نگه داشته می{Z}شود و پس از مدت مشخصی خودکار پاک می{Z}شود.\n"
        f"• با دکمهٔ «حذف داده{Z}های من» در /settings همه را فوراً پاک کنید."
    )


# ------------------------------------------------------------------ settings

SETTINGS_TITLE: Final[str] = (
    f"⚙️ تنظیمات\nاین تنظیمات برای گزارش{Z}های نسخه{Z}های بعدی ذخیره می{Z}شود."
)
DETAIL_SHORT: Final[str] = "کوتاه"
DETAIL_FULL: Final[str] = "کامل"
ON: Final[str] = "روشن"
OFF: Final[str] = "خاموش"


def btn_detail(full: bool) -> str:
    return f"جزئیات گزارش: {DETAIL_FULL if full else DETAIL_SHORT}"


def btn_attach_txt(on: bool) -> str:
    return f"پیوست فایل متنی: {ON if on else OFF}"


def btn_low_conf(on: bool) -> str:
    return f"فهرست متن{Z}های کم{Z}اطمینان: {ON if on else OFF}"


BTN_DELETE: Final[str] = f"🗑 حذف داده{Z}های من"
DELETE_CONFIRM: Final[str] = (
    f"آیا مطمئن هستید؟ تنظیمات، شمارنده{Z}ها و رویدادهای ثبت{Z}شدهٔ شما فوراً حذف می{Z}شود."
)
BTN_DELETE_YES: Final[str] = "بله، حذف کن"
BTN_DELETE_NO: Final[str] = "انصراف"
DELETED: Final[str] = f"✅ داده{Z}های شما حذف شد."
# Rows are deleted but the WAL checkpoint was blocked (storage/db.py, PHASE_2.md §8.1).
DELETED_WAL_PENDING: Final[str] = (
    f"✅ رکوردهای شما از پایگاه داده حذف شد. "
    f"پاک{Z}سازی نسخه{Z}های قدیمی در فایل WAL پایگاه داده هنوز انجام نشده است "
    f"و به{Z}طور خودکار دوباره تلاش می{Z}شود."
)
DELETE_CANCELLED: Final[str] = "حذف لغو شد."
SAVED: Final[str] = "ذخیره شد"


# ------------------------------------------------------------------ stats


def user_stats(*, images: int, errors: int, average_ms: int, days: int) -> str:
    return (
        "📊 آمار شما\n"
        f"• تصاویر پردازش{Z}شده: {images}\n"
        f"• درخواست{Z}های ناموفق: {errors}\n"
        f"• میانگین زمان پردازش: {average_ms} میلی{Z}ثانیه\n"
        f"• روزهای دارای فعالیت (در بازهٔ نگهداری): {days}"
    )


def global_stats(
    *, images: int, errors: int, average_ms: int, days: int, users_with_settings: int
) -> str:
    return (
        "\n\n🛡 آمار کلی (مدیر)\n"
        f"• تصاویر پردازش{Z}شده: {images}\n"
        f"• درخواست{Z}های ناموفق: {errors}\n"
        f"• میانگین زمان پردازش: {average_ms} میلی{Z}ثانیه\n"
        f"• تعداد روزهای ثبت{Z}شده: {days}\n"
        f"• کاربران دارای تنظیمات: {users_with_settings}"
    )


# ------------------------------------------------------------------ processing

RECEIVING: Final[str] = "📥 در حال دریافت تصویر…"
PROCESSING: Final[str] = "⏳ در حال پردازش…"
PHOTO_HINT: Final[str] = (
    f"💡 این تصویر به{Z}صورت عکس فشرده ارسال شد. برای نتیجهٔ بهتر، آن را به{Z}صورت فایل بفرستید."
)


def queued(position: int) -> str:
    return f"🕒 در صف پردازش؛ نوبت شما: {position}"


def image_facts(
    *,
    fmt: str,
    width: int,
    height: int,
    original_width: int,
    original_height: int,
    rotated: bool,
    had_metadata: bool,
    frame_count: int,
) -> list[str]:
    """Facts about the received image (Phase 2), shown with every successful result."""
    lines = [f"• قالب: {fmt}", f"• ابعاد: {width}×{height} پیکسل"]
    if rotated:
        lines.append(
            f"• جهت تصویر بر اساس اطلاعات دوربین اصلاح شد "
            f"(ابعاد اصلی: {original_width}×{original_height})."
        )
    if had_metadata:
        lines.append(f"• فراداده{Z}های تصویر (مانند موقعیت مکانی) در نسخهٔ کاری حذف شد.")
    if frame_count > 1:
        lines.append(f"• فایل {frame_count} صفحه داشت؛ فقط صفحهٔ اول بررسی شد.")
    return lines


def result(facts: list[str]) -> str:
    """Reply when OCR is disabled (``OCR_ENABLED=false``): image facts only."""
    lines = ["✅ تصویر دریافت و بررسی اولیه شد.", *facts, ""]
    lines.append(f"ℹ️ استخراج متن غیرفعال است و تحلیل کیفیت و تشخیص نوع تصویر هم اجرا نمی{Z}شود.")
    return "\n".join(lines)


# ------------------------------------------------------------------ Phase 3 OCR text
#
# An interim plain-text display of the OCR result (no parse_mode, so nothing in the
# text is interpreted). The full report is Phase 6. Recognised text is shown as
# ``text_norm`` in reading order; it is never corrected or translated. Words below the
# confident tier are marked, unreadable words and lines are replaced by a marker, never
# by a guess.

UNREADABLE_MARK: Final[str] = "[ناخوانا]"
LOW_CONFIDENCE_MARK: Final[str] = "(?)"
# Telegram's limit is 4096 UTF-16 units per message; leave room for the header.
MESSAGE_LIMIT: Final[int] = 3800
# Bidi embedding/override/isolate controls: removed from displayed OCR text so that a
# recognised string can never reorder the surrounding message.
_BIDI_CONTROLS: Final[dict[int, None]] = dict.fromkeys(
    [*range(0x202A, 0x202F), *range(0x2066, 0x206A)]
)


def _display_line(line: "OcrLine") -> str:
    if line.tier == "unreadable":
        return UNREADABLE_MARK
    parts: list[str] = []
    for word in line.words:
        if word.tier == "unreadable":
            if not parts or parts[-1] != UNREADABLE_MARK:
                parts.append(UNREADABLE_MARK)
            continue
        text = word.text_norm.translate(_BIDI_CONTROLS)
        parts.append(text + LOW_CONFIDENCE_MARK if word.tier == "low" else text)
    return " ".join(parts)


def ocr_result(
    ocr: "OcrResult",
    facts: list[str],
    quality: "QualityResult | None" = None,
    classification: "ClassificationResult | None" = None,
) -> list[str]:
    """The OCR reply with the quality report and the image type, split into messages of
    at most ``MESSAGE_LIMIT`` characters. The quality report comes first: it tells the
    user whether to retake the photo before they read the text."""
    from image_inspector.bot.classify_fa import classification_section
    from image_inspector.bot.quality_fa import quality_section

    head: list[str] = []
    not_recognised = sum(1 for u in ocr.unreadable if u.reason == "not_recognised")
    if ocr.text_detected:
        head.append("✅ متن تصویر استخراج شد.")
        head.append(f"• تعداد خطوط: {ocr.stats.line_count}")
        head.append(f"• میانگین اطمینان: {round(ocr.stats.mean_confidence * 100)}%")
    else:
        head.append("🔍 متنی در این تصویر شناسایی نشد.")
    head.extend(facts)
    if ocr.orientation_degrees:
        head.append(
            f"• تصویر چرخیده بود و پیش از خواندن {ocr.orientation_degrees} درجه چرخانده شد."
        )
    words = [w for line in ocr.lines for w in line.words]
    if any(w.tier == "low" for w in words):
        head.append(f"• کلمات با اطمینان کم با {LOW_CONFIDENCE_MARK} مشخص شده{Z}اند.")
    if any(line.tier == "unreadable" for line in ocr.lines) or any(
        w.tier == "unreadable" for w in words
    ):
        head.append(
            f"• بخش{Z}های ناخوانا با {UNREADABLE_MARK} مشخص شده{Z}اند و حدس زده نشده{Z}اند."
        )
    if not_recognised:
        head.append(f"• در {not_recognised} ناحیه از تصویر نشانهٔ متن دیده شد که خوانده نشد.")
    if ocr.truncated:
        head.append(f"• متن بیش از حد طولانی بود و فقط بخشی از آن نمایش داده می{Z}شود.")
    head.append("")
    head.extend(quality_section(quality))
    head.append("")
    head.extend(classification_section(classification))
    if not ocr.text_detected:
        return ["\n".join(head)]

    body: list[str] = ["", "📝 متن:"]
    previous_block = None
    for line in ocr.lines:
        if previous_block is not None and line.block != previous_block:
            body.append("")
        previous_block = line.block
        body.append(_display_line(line))

    messages: list[str] = []
    current = "\n".join(head)
    for row in body:
        candidate = f"{current}\n{row}" if current else row
        if len(candidate) > MESSAGE_LIMIT and current:
            messages.append(current)
            current = row
        else:
            current = candidate
    messages.append(current)
    return [m[:MESSAGE_LIMIT] for m in messages]


NOT_IMAGE_MESSAGE: Final[str] = (
    f"🙏 فقط تصویر پذیرفته می{Z}شود (به{Z}صورت عکس یا فایل تصویری). "
    f"قالب{Z}های مجاز: {FORMATS}. راهنما: /help"
)

ERRORS: Final[dict[ErrorCode, str]] = {
    ErrorCode.NOT_AN_IMAGE: NOT_IMAGE_MESSAGE,
    ErrorCode.FILE_TOO_LARGE: "⚠️ حجم فایل بیش از حد مجاز است. راهنما: /help",
    ErrorCode.UNSUPPORTED_FORMAT: (
        f"⚠️ قالب این فایل پشتیبانی نمی{Z}شود. قالب{Z}های مجاز: {FORMATS}."
    ),
    ErrorCode.IMAGE_CORRUPT: "⚠️ فایل تصویر خراب است یا قابل خواندن نیست.",
    ErrorCode.IMAGE_TOO_LARGE: "⚠️ ابعاد تصویر بیش از حد مجاز است. راهنما: /help",
    ErrorCode.IMAGE_TOO_SMALL: "⚠️ تصویر بیش از حد کوچک است. راهنما: /help",
    ErrorCode.DOWNLOAD_FAILED: "⚠️ دریافت فایل از تلگرام ناموفق بود. لطفاً دوباره بفرستید.",
    ErrorCode.ACCESS_DENIED: "⛔️ شما اجازهٔ استفاده از این ربات را ندارید.",
    ErrorCode.RATE_LIMITED: f"⏱ تعداد درخواست{Z}ها زیاد است. لطفاً یک دقیقه بعد دوباره تلاش کنید.",
    ErrorCode.USER_BUSY: "⏳ تصویر قبلی شما هنوز در حال پردازش است. لطفاً صبر کنید.",
    ErrorCode.QUEUE_FULL: "🚦 سرور در حال حاضر شلوغ است. لطفاً کمی بعد دوباره تلاش کنید.",
    ErrorCode.SHUTTING_DOWN: (
        f"🔧 ربات در حال راه{Z}اندازی مجدد است. لطفاً کمی بعد دوباره تلاش کنید."
    ),
    ErrorCode.JOB_TIMEOUT: "⌛️ پردازش تصویر بیش از حد طول کشید و متوقف شد.",
    ErrorCode.WORKER_CRASHED: "❌ پردازش این تصویر با خطا متوقف شد. لطفاً دوباره تلاش کنید.",
    ErrorCode.WORKER_MEMORY: "⚠️ پردازش این تصویر به حافظهٔ بیش از حد نیاز داشت و متوقف شد.",
}
_INTERNAL: Final[str] = "❌ خطای داخلی رخ داد. لطفاً دوباره تلاش کنید."
# Errors that show the correlation ID so that the user can report the problem.
SHOW_REFERENCE: Final[frozenset[ErrorCode]] = frozenset(
    {
        ErrorCode.INTERNAL,
        ErrorCode.WORKER_CRASHED,
        ErrorCode.WORKER_UNAVAILABLE,
        ErrorCode.PROTOCOL,
        ErrorCode.STORAGE,
        ErrorCode.JOB_TIMEOUT,
        ErrorCode.WORKER_MEMORY,
        ErrorCode.DOWNLOAD_FAILED,
    }
)


def error(code: ErrorCode, correlation_id: str | None) -> str:
    text = ERRORS.get(code, _INTERNAL)
    if correlation_id and (code in SHOW_REFERENCE or code not in ERRORS):
        text += f"\nکد پیگیری: {correlation_id}"
    return text
