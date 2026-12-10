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


def help_text(
    *,
    max_mb: int,
    max_megapixels: int,
    min_side: int,
    per_minute: int,
    storage_enabled: bool = False,
    quota_text: str = "",
) -> str:
    head = (
        "📖 راهنما\n\n"
        f"• قالب{Z}های پشتیبانی{Z}شده: {FORMATS} (از تصاویر چندصفحه{Z}ای فقط صفحهٔ اول).\n"
        f"• حداکثر حجم فایل: {max_mb} مگابایت.\n"
        f"• حداکثر ابعاد: {max_megapixels} مگاپیکسل؛ حداقل ضلع: {min_side} پیکسل.\n"
        f"• حداکثر {per_minute} تصویر در دقیقه و هر بار فقط یک تصویر در حال پردازش.\n\n"
        f"• نتیجه فقط اطلاعات تأییدنشده است؛ هیچ واریز، رسید یا پرداختی تأیید نمی{Z}شود.\n\n"
        "💡 نکته برای عکس بهتر: نور کافی، بدون لرزش، کاغذ صاف و کامل در کادر.\n\n"
        "🔒 حریم خصوصی:\n"
        f"• برای تحلیل، تصویر به «پردازشگر تصویر» ارسال می{Z}شود؛ "
        f"این پردازشگر یک سرویس خارجی و بیرون از سرور این ربات است.\n"
    )
    if not storage_enabled:
        return head + (
            f"• تصویر فقط موقتاً روی سرور ربات نگه داشته و بلافاصله پس از پردازش حذف می{Z}شود.\n"
            f"• محتوای تصویر، متن پیام و نام فایل ذخیره نمی{Z}شود.\n"
            f"• فقط تنظیمات و شمارنده{Z}های آماری با یک شناسهٔ مستعار (نه شناسهٔ تلگرام) "
            f"نگه داشته می{Z}شود و پس از مدت مشخصی خودکار پاک می{Z}شود.\n"
            f"• با دکمهٔ «حذف داده{Z}های من» در /settings همه را فوراً پاک کنید."
        )
    return head + (
        f"• تصویر اصلی (همراه با فراداده{Z}های آن، مانند موقعیت مکانی)، نسخهٔ آماده{Z}شده، "
        f"تصویر کوچک و متن استخراج{Z}شده به{Z}صورت رمزگذاری{Z}شده و فقط برای شما ذخیره "
        f"می{Z}شود. هیچ مدیری به محتوای شما دسترسی ندارد.\n"
        f"• دکمهٔ «🗑 حذف» زیر هر گزارش، تصویر را به «حذف{Z}شده{Z}ها» (/deleted) می{Z}برد؛ "
        f"تا 30 روز قابل بازگرداندن است و پس از آن خودکار برای همیشه حذف می{Z}شود.\n"
        f"• حذف دائمی: تصویر و داده{Z}های آن فوراً از دسترس خارج می{Z}شوند و حداکثر ظرف 7 روز "
        f"از نسخه{Z}های پشتیبان پاک و به{Z}صورت رمزنگاری غیرقابل بازیابی می{Z}شوند "
        f"(به شرط آن{Z}که سرویس مدیریت کلید، حذف کلید را طبق زمان{Z}بندی انجام دهد).\n"
        f"• آمار روزانهٔ شما (تعداد تصاویر، توکن{Z}ها و هزینهٔ تخمینی؛ بدون هیچ محتوایی) "
        f"پس از حذف تک{Z}تصویرها تا 400 روز باقی می{Z}ماند و با «حذف داده{Z}های من» پاک می{Z}شود.\n"
        f"• فضای ذخیرهٔ هر کاربر: {quota_text} (شامل حذف{Z}شده{Z}ها). "
        f"تصاویر قدیمی هرگز خودکار حذف نمی{Z}شوند.\n"
        f"• نسخه{Z}های بیرون از این ربات، مانند تاریخچهٔ گفت{Z}وگوی تلگرام و داده{Z}هایی که "
        f"پردازشگر تصویر طبق شرایط خود نگه می{Z}دارد، شامل این حذف نمی{Z}شوند.\n"
        f"• با دکمهٔ «حذف داده{Z}های من» در /settings همه{Z}چیز فوراً حذف می{Z}شود."
    )


def size_text(num_bytes: int) -> str:
    """'2 گیگابایت', '150 مگابایت' (ASCII digits)."""
    gib = 1024**3
    if num_bytes >= gib and num_bytes % gib == 0:
        return f"{num_bytes // gib} گیگابایت"
    return f"{max(1, round(num_bytes / 1024**2))} مگابایت"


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
# With secure storage enabled (Plan §8.1 delete-all, §8.8 disclosure).
DELETE_CONFIRM_STORAGE: Final[str] = (
    f"آیا مطمئن هستید؟ همهٔ داده{Z}های شما فوراً و برای همیشه حذف می{Z}شود: همهٔ تصاویر "
    f"(از جمله حذف{Z}شده{Z}ها)، متن{Z}های استخراج{Z}شده، سوابق مصرف، آمار روزانه، تنظیمات "
    f"و رویدادها. این کار برگشت{Z}پذیر نیست. نسخه{Z}های پشتیبان حداکثر ظرف 7 روز پاک و "
    f"غیرقابل بازیابی می{Z}شوند."
)
DELETED_STORAGE: Final[str] = (
    f"✅ همهٔ داده{Z}های شما حذف شد و دیگر در دسترس نیست. نسخه{Z}های پشتیبان حداکثر ظرف "
    f"7 روز پاک و غیرقابل بازیابی می{Z}شوند."
)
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


def needs_review(count: int) -> str:
    """The P10 review count; editing happens in the Mini App only."""
    return f"\n• تصاویر نیازمند بازبینی: {count}"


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
        "🔧 احراز هویت با پردازشگر تصویر ناموفق بود. لطفاً به مدیر ربات اطلاع دهید."
    ),
    ErrorCode.VISION_BALANCE: (
        "🔧 اعتبار حساب پردازشگر تصویر کافی نیست. لطفاً به مدیر ربات اطلاع دهید."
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
        "🚧 پردازشگر تصویر در حال حاضر در دسترس نیست. لطفاً کمی بعد دوباره تلاش کنید."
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
    # P8: queue, limits and cost controls.
    ErrorCode.USER_QUEUE_FULL: (
        "🚦 حداکثر تعداد تصویرهای در صف شما پر است. لطفاً صبر کنید تا تصویرهای قبلی تمام شوند."
    ),
    ErrorCode.DAILY_LIMIT: (
        f"📊 به سقف روزانهٔ تعداد تصویرهای شما رسیده{Z}اید. فردا دوباره می{Z}توانید تصویر بفرستید."
    ),
    ErrorCode.MONTHLY_LIMIT: (
        f"📊 به سقف ماهانهٔ تعداد تصویرهای شما رسیده{Z}اید. "
        f"ماه بعد دوباره می{Z}توانید تصویر بفرستید."
    ),
    ErrorCode.USER_COST_LIMIT: (
        f"📊 به سقف هزینهٔ تخمینی ماهانهٔ شما رسیده{Z}اید؛ این تصویر پردازش نشد و هزینه{Z}ای ندارد."
    ),
    ErrorCode.GLOBAL_COST_LIMIT: (
        f"🚧 سقف هزینهٔ سرویس برای این دوره پر شده است؛ تصویر پردازش نشد و هزینه{Z}ای ندارد. "
        f"لطفاً بعداً دوباره تلاش کنید."
    ),
    ErrorCode.CANCELLED: f"🚫 لغو شد؛ درخواستی به پردازشگر تصویر فرستاده نشد و هزینه{Z}ای ندارد.",
    ErrorCode.INTERRUPTED: (
        f"⚠️ پردازش این تصویر به{Z}دلیل راه{Z}اندازی مجدد ربات قطع شد. ممکن است درخواست فرستاده و "
        f"هزینه شده باشد؛ برای جلوگیری از هزینهٔ دوباره، خودکار تکرار نمی{Z}شود."
    ),
    ErrorCode.PROVIDER_PAUSED: (
        f"⏸ ارسال به پردازشگر تصویر به{Z}دلیل خطاهای پیاپی موقتاً متوقف است. لطفاً کمی بعد "
        f"دوباره تلاش کنید."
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


# ------------------------------------------------------------------ secure storage (P7)

MAINTENANCE: Final[str] = (
    f"🔧 ربات موقتاً در حالت نگه{Z}داری است و تصویر جدیدی نمی{Z}پذیرد و داده{Z}های ذخیره{Z}شده "
    f"را نمایش نمی{Z}دهد. لطفاً کمی بعد دوباره تلاش کنید."
)
STORAGE_FAILED: Final[str] = (
    f"❌ ذخیرهٔ امن تصویر ممکن نشد؛ تصویر پردازش نشد و هزینه{Z}ای ثبت نشد. "
    f"لطفاً کمی بعد دوباره تلاش کنید."
)


def quota_exceeded(quota_text: str) -> str:
    return (
        f"📦 فضای ذخیرهٔ شما ({quota_text}) پر است؛ این تصویر پردازش نشد و هزینه{Z}ای ندارد. "
        f"با حذف دائمی تصاویر یا خالی کردن «حذف{Z}شده{Z}ها» (/deleted) فضا آزاد کنید. "
        f"تصاویر قدیمی هرگز خودکار حذف نمی{Z}شوند."
    )


UNKNOWN: Final[str] = "نامشخص"
PASS1_LABEL: Final[str] = "استخراج اولیه"
PASS2_LABEL: Final[str] = "بازبینی و اصلاح"
USAGE_NOTE: Final[str] = f"هزینه{Z}ها تخمینی است و ممکن است با صورت{Z}حساب واقعی متفاوت باشد."


def usage_line(
    *,
    attempt: int,
    attempts: int,
    input_tokens: int | None,
    output_tokens: int | None,
    total_tokens: int | None,
    cost_usd: str | None,
    label: str = PASS1_LABEL,
) -> str:
    """One request (Plan §9.4); unknown values are «نامشخص», never 0."""
    pass_label = label

    def n(value: int | None) -> str:
        return UNKNOWN if value is None else str(value)

    label = pass_label if attempts == 1 else f"{pass_label} (تلاش {attempt})"
    cost = UNKNOWN if cost_usd is None else f"{cost_usd} دلار"
    return (
        f"{label}: ورودی {n(input_tokens)}، خروجی {n(output_tokens)}، "
        f"مجموع {n(total_tokens)} توکن — هزینهٔ تخمینی {cost}"
    )


BTN_IMAGE_DELETE: Final[str] = "🗑 حذف"
IMAGE_SOFT_DELETED: Final[str] = (
    f"🗑 تصویر به «حذف{Z}شده{Z}ها» منتقل شد و تا 30 روز قابل بازگرداندن است: /deleted"
)
IMAGE_NOT_FOUND: Final[str] = "این مورد پیدا نشد یا قبلاً حذف شده است."
BTN_RESTORE: Final[str] = "♻️ بازگرداندن"
BTN_PURGE: Final[str] = "❌ حذف دائمی"
BTN_EMPTY_TRASH: Final[str] = f"🧹 خالی کردن حذف{Z}شده{Z}ها"
RESTORED: Final[str] = "♻️ تصویر بازگردانده شد."
PURGE_CONFIRM: Final[str] = (
    f"این تصویر و همهٔ داده{Z}های آن برای همیشه حذف می{Z}شود و قابل بازگرداندن نیست. "
    f"آمار روزانهٔ شما (بدون محتوا) باقی می{Z}ماند. ادامه می{Z}دهید؟"
)
EMPTY_CONFIRM: Final[str] = (
    f"همهٔ موارد «حذف{Z}شده{Z}ها» برای همیشه حذف می{Z}شوند و قابل بازگرداندن نیستند. "
    f"آمار روزانهٔ شما (بدون محتوا) باقی می{Z}ماند. ادامه می{Z}دهید؟"
)
PURGED: Final[str] = (
    f"✅ برای همیشه حذف شد و دیگر در دسترس نیست. نسخه{Z}های پشتیبان حداکثر ظرف 7 روز "
    f"پاک و غیرقابل بازیابی می{Z}شوند."
)
# Short toasts (Telegram limits callback answers to 200 characters).
PURGED_SHORT: Final[str] = "✅ برای همیشه حذف شد."
DELETED_SHORT: Final[str] = f"✅ همهٔ داده{Z}های شما حذف شد."
MAINTENANCE_SHORT: Final[str] = f"🔧 ربات موقتاً در حالت نگه{Z}داری است."
TRASH_EMPTY: Final[str] = f"🗑 «حذف{Z}شده{Z}ها» خالی است."
STORAGE_OFF: Final[str] = f"ذخیره{Z}سازی تصاویر در این ربات فعال نیست."


def trash_title(count: int, shown: int) -> str:
    more = f" ({shown} مورد اخیر نمایش داده می{Z}شود)" if shown < count else ""
    return (
        f"🗑 حذف{Z}شده{Z}ها: {count} مورد{more}\n"
        f"هر مورد پس از 30 روز خودکار برای همیشه حذف می{Z}شود."
    )


def trash_item(*, index: int, deleted_day: str, days_left: int, size_kb: int) -> str:
    return (
        f"{index}. حذف{Z}شده در {deleted_day} — {days_left} روز تا حذف دائمی — {size_kb} کیلوبایت"
    )


def error(code: ErrorCode, correlation_id: str | None) -> str:
    text = ERRORS.get(code, _INTERNAL)
    if correlation_id and (code in SHOW_REFERENCE or code not in ERRORS):
        text += f"\nکد پیگیری: {correlation_id}"
    return text


# ------------------------------------------------------------------ queue (P8)

BTN_CANCEL: Final[str] = "✖️ لغو"
BTN_REANALYSE: Final[str] = f"🔁 تحلیل دوباره (هزینه{Z}دار)"
CANCEL_QUEUED: Final[str] = ERRORS[ErrorCode.CANCELLED]
CANCEL_IN_FLIGHT: Final[str] = (
    f"⏳ درخواست به پردازشگر تصویر فرستاده شده و قابل پس{Z}گرفتن نیست. نتیجه و هزینهٔ آن "
    f"ثبت و نمایش داده می{Z}شود و مرحلهٔ دیگری شروع نمی{Z}شود."
)
CANCEL_NOT_POSSIBLE: Final[str] = "این تصویر دیگر قابل لغو نیست؛ برای پاک کردن، آن را حذف کنید."
CANCELLED_RESULT_HEADER: Final[str] = "🚫 لغوشده — نتیجهٔ درخواستِ در جریان"
DUPLICATE_REUSED: Final[str] = (
    f"♻️ این تصویر قبلاً تحلیل شده است؛ نتیجهٔ قبلی بدون درخواست تازه و بدون هزینه نمایش "
    f"داده می{Z}شود."
)
REANALYSE_STARTED: Final[str] = f"🔁 تحلیل دوباره در صف قرار گرفت (هزینه{Z}دار)."
DUPLICATE_UPDATE: Final[str] = f"ℹ️ این پیام قبلاً دریافت شده است و دوباره پردازش نمی{Z}شود."
WAITING_FOR_DUPLICATE: Final[str] = (
    f"⏳ همین تصویر هم{Z}اکنون در حال پردازش است؛ نتیجهٔ آن برای این پیام هم نمایش داده می{Z}شود."
)


def limit_warning(kind: str, remaining_today: int | None) -> str:
    if kind == "daily":
        left = f" (باقی{Z}مانده امروز: {remaining_today})" if remaining_today is not None else ""
        return f"⚠️ به 80% سقف روزانهٔ تصویرهای خود رسیده{Z}اید{left}."
    if kind == "monthly":
        return f"⚠️ به 80% سقف ماهانهٔ تصویرهای خود رسیده{Z}اید."
    return f"⚠️ به 80% سقف هزینهٔ تخمینی ماهانهٔ خود رسیده{Z}اید."
