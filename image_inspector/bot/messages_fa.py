"""All user-facing Persian (RTL) bot texts.

* Digits are ASCII (project rule: reports use ASCII digits, see ``report/digits.py``).
* The zero-width non-joiner (U+200C) is written as ``{Z}`` through f-strings, because
  invisible characters must never appear literally in source (Trojan Source rule).
* No text ever echoes user content (filenames, captions, message text).
* Telegram renders Persian text right-to-left automatically; no bidi control
  characters are inserted.
"""

from typing import Final

from image_inspector.errors import ErrorCode

Z: Final[str] = chr(0x200C)  # zero-width non-joiner (never literal in source)

FORMATS: Final[str] = "JPEG، PNG، WEBP، BMP، TIFF"


def welcome() -> str:
    return (
        "سلام! 👋\n"
        "من «بازرس تصویر» هستم. "
        f"تصویر رسید بانکی، کارت بانکی یا اسکرین{Z}شات پرداخت را برایم بفرستید "
        f"تا اطلاعات آن را استخراج کنم.\n\n"
        f"📎 برای بهترین نتیجه، تصویر را «به{Z}صورت فایل» بفرستید، نه به{Z}صورت عکس فشرده.\n\n"
        f"⚠️ اطلاعات استخراج{Z}شده تأییدنشده است و به معنای تأیید واریز، "
        f"اصالت رسید یا تسویهٔ پرداخت نیست.\n\n"
        "راهنما: /help   تنظیمات: /settings   آمار: /stats"
    )


def help_text(*, max_mb: int, max_megapixels: int, min_side: int, per_minute: int) -> str:
    return (
        "📖 راهنما\n\n"
        f"• قالب{Z}های پشتیبانی{Z}شده: {FORMATS} (از تصاویر چندصفحه{Z}ای فقط صفحهٔ اول).\n"
        f"• حداکثر حجم فایل: {max_mb} مگابایت.\n"
        f"• حداکثر ابعاد: {max_megapixels} مگاپیکسل؛ حداقل ضلع: {min_side} پیکسل.\n"
        f"• حداکثر {per_minute} تصویر در دقیقه و هر بار فقط یک تصویر در حال پردازش.\n\n"
        f"• نتیجه فقط اطلاعات تأییدنشده است؛ هیچ واریز، رسید یا پرداختی تأیید نمی{Z}شود.\n\n"
        "💡 نکته برای عکس بهتر: نور کافی، بدون لرزش، کاغذ صاف و کامل در کادر.\n\n"
        "🔒 حریم خصوصی:\n"
        f"• برای تحلیل، تصویر به سرویس خارجی DeepSeek ارسال می{Z}شود "
        f"(شرکت DeepSeek خارج از این ربات است).\n"
        f"• تصویر فقط موقتاً روی سرور ربات نگه داشته و بلافاصله پس از پردازش حذف می{Z}شود.\n"
        f"• محتوای تصویر، متن پیام و نام فایل ذخیره نمی{Z}شود.\n"
        f"• فقط تنظیمات و شمارنده{Z}های آماری با یک شناسهٔ مستعار (نه شناسهٔ تلگرام) "
        f"نگه داشته می{Z}شود و پس از مدت مشخصی خودکار پاک می{Z}شود.\n"
        f"• با دکمهٔ «حذف داده{Z}های من» در /settings همه را فوراً پاک کنید."
    )


# ------------------------------------------------------------------ settings

SETTINGS_TITLE: Final[str] = f"⚙️ تنظیمات\nاین تنظیمات روی گزارش تصویرهای بعدی شما اعمال می{Z}شود."
DETAIL_SHORT: Final[str] = "کوتاه"
DETAIL_FULL: Final[str] = "کامل"
ON: Final[str] = "روشن"
OFF: Final[str] = "خاموش"


def btn_detail(full: bool) -> str:
    return f"جزئیات گزارش: {DETAIL_FULL if full else DETAIL_SHORT}"


def btn_attach_txt(on: bool) -> str:
    return f"پیوست فایل متنی: {ON if on else OFF}"


def btn_low_conf(on: bool) -> str:
    return f"فهرست موارد نامطمئن: {ON if on else OFF}"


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
ANALYSING: Final[str] = "🔎 در حال تحلیل تصویر با پردازشگر تصویر… (ممکن است کمی طول بکشد)"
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
    ErrorCode.VISION_NOT_CONFIGURED: (
        "🔧 سرویس تحلیل تصویر هنوز پیکربندی نشده است. لطفاً به مدیر ربات اطلاع دهید."
    ),
    ErrorCode.VISION_AUTH: (
        "🔧 احراز هویت با سرویس تحلیل تصویر (DeepSeek) ناموفق بود. لطفاً به مدیر ربات اطلاع دهید."
    ),
    ErrorCode.VISION_BALANCE: (
        "🔧 اعتبار حساب سرویس تحلیل تصویر (DeepSeek) کافی نیست. لطفاً به مدیر ربات اطلاع دهید."
    ),
    ErrorCode.VISION_RATE_LIMITED: (
        f"⏱ سرویس تحلیل تصویر در حال حاضر درخواست{Z}های زیادی دارد. لطفاً کمی بعد دوباره تلاش کنید."
    ),
    ErrorCode.VISION_TIMEOUT: (
        "⌛️ پاسخ سرویس تحلیل تصویر بیش از حد طول کشید. لطفاً دوباره تلاش کنید."
    ),
    ErrorCode.VISION_NETWORK: (
        "🌐 ارتباط با سرویس تحلیل تصویر برقرار نشد. لطفاً کمی بعد دوباره تلاش کنید."
    ),
    ErrorCode.VISION_UNAVAILABLE: (
        "🚧 سرویس تحلیل تصویر (DeepSeek) در حال حاضر در دسترس نیست. لطفاً کمی بعد دوباره تلاش کنید."
    ),
    ErrorCode.VISION_REJECTED: (
        "⚠️ سرویس تحلیل تصویر این درخواست را نپذیرفت. لطفاً تصویر دیگری بفرستید."
    ),
    ErrorCode.VISION_IMAGE_TOO_LARGE: (
        f"⚠️ تصویر برای سرویس تحلیل بیش از حد بزرگ است. لطفاً تصویر کوچک{Z}تری بفرستید."
    ),
    ErrorCode.VISION_REFUSED: ("⚠️ سرویس تحلیل تصویر از پردازش این تصویر خودداری کرد."),
    ErrorCode.VISION_BAD_RESPONSE: (
        "⚠️ سرویس تحلیل تصویر پاسخی برنگرداند یا پاسخ آن قابل دریافت نبود. لطفاً دوباره تلاش کنید."
    ),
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
        ErrorCode.VISION_BAD_RESPONSE,
        ErrorCode.VISION_UNAVAILABLE,
    }
)


def error(code: ErrorCode, correlation_id: str | None) -> str:
    text = ERRORS.get(code, _INTERNAL)
    if correlation_id and (code in SHOW_REFERENCE or code not in ERRORS):
        text += f"\nکد پیگیری: {correlation_id}"
    return text
