"""Ground-truth text for the Phase 3 OCR benchmark (synthetic, written for this project).

Strings are in Unicode logical order. ZWNJ (U+200C) is written as ``{Z}`` and expanded by
:func:`expand`, so no invisible character appears literally in source.
"""

from typing import Final

Z: Final[str] = chr(0x200C)


def expand(text: str) -> str:
    return text.replace("{Z}", Z)


PERSIAN: Final[list[str]] = [
    expand(s)
    for s in (
        "کتاب{Z}های جدید در کتابخانه مرکزی قرار گرفت",
        "لطفاً فرم ثبت{Z}نام را با دقت پر کنید",
        "جلسه بعدی روز شنبه ساعت ۱۰ برگزار می{Z}شود",
        "هزینه ارسال برای همه شهرها یکسان است",
        "پژوهشگران گزارش تازه{Z}ای منتشر کردند",
        "چشم{Z}انداز اقتصادی سال آینده روشن است",
        "گل{Z}های باغچه در بهار شکوفه می{Z}دهند",
        "شماره تماس پشتیبانی ۰۲۱۸۸۷۶۵۴۳۲ است",
        "دانشجویان باید تا پایان ماه مدارک را تحویل دهند",
        "این محصول دارای دو سال ضمانت است",
        "قیمت هر کیلو سیب ۸۵۰۰۰ ریال اعلام شد",
        "ژاله بر برگ درختان نشسته بود",
        "مدیر شرکت از کارکنان قدردانی کرد",
        "آموزش زبان فارسی برای کودکان آسان نیست",
        "نامه{Z}ای از اداره پست دریافت کردیم",
        "ساختمان شماره ۴۲ در خیابان آزادی است",
        "پرواز تهران به مشهد با تأخیر انجام شد",
        "همه دانش{Z}آموزان در آزمون شرکت کردند",
        "گزارش مالی سه{Z}ماهه اول آماده شده است",
        "برای دریافت کارت به باجه شماره ۳ مراجعه کنید",
        "هوای امروز آفتابی و کمی سرد است",
        "کارگاه آموزشی در روز ۱۵ آذر ۱۴۰۳ برگزار شد",
        "فروشگاه از ساعت ۹ صبح تا ۸ شب باز است",
        "رسید پرداخت را تا پایان هفته نگه دارید",
        "چگونه می{Z}توانم رمز عبور خود را تغییر دهم؟",
        "نتیجه آزمایش خون شما آماده است",
        "ورود افراد متفرقه ممنوع است",
        "بیمارستان در نزدیکی میدان اصلی قرار دارد",
        "لطفاً پیش از خروج چراغ{Z}ها را خاموش کنید",
        "شرکت{Z}کنندگان باید کارت شناسایی همراه داشته باشند",
        "فهرست کالاهای موجود در انبار به{Z}روز شد",
        "قرارداد اجاره برای یک سال تمدید شد",
        "مبلغ کل فاکتور ۲۴۵۰۰۰۰ تومان است",
        "کودکان در پارک بازی می{Z}کنند",
        "ژنراتور برق اضطراری روشن شد",
        "گواهینامه رانندگی شما تمدید شد",
        "اطلاعات بیشتر در پایگاه اینترنتی موجود است",
        "پیشنهاد{Z}های خود را برای ما بفرستید",
        "صندوق پستی ۱۹۳۹۵ در تهران است",
        "نرخ تورم به ۳۵ درصد رسید",
    )
]

ENGLISH: Final[list[str]] = [
    "The quarterly report is ready for review",
    "Please submit the form before Friday",
    "Meeting room B is on the third floor",
    "Total amount due: 1,250.00 USD",
    "Invoice number 2024-0573",
    "Keep this receipt for your records",
    "The museum opens at 9:30 every morning",
    "Call 555-0147 for technical support",
    "All visitors must sign in at the front desk",
    "Delivery is free for orders over 50 dollars",
    "The quick brown fox jumps over the lazy dog",
    "Temperature today will reach 18 degrees",
    "Your password must contain 8 characters",
    "Flight 742 to London has been delayed",
    "Return the library books by June 14",
    "Warranty covers parts and labour for two years",
    "Press the green button to start the machine",
    "Parking is not allowed on this side of the street",
    "Order ID: A7X-91352",
    "Battery level is 85 percent",
    "Lunch will be served in the main hall",
    "Exit through the doors on your left",
    "The package weighs 3.2 kilograms",
    "Contact the support desk at extension 12",
    "Bring your student card to the exam",
    "Handle with care: fragile glass inside",
    "Store at room temperature only",
    "Version 4.7 was released last week",
    "Check the expiry date before use",
    "Thank you for shopping with us",
    "Doors close five minutes before departure",
    "Scan the code to download the app",
]

# Persian base direction with embedded Latin words and numbers.
MIXED: Final[list[str]] = [
    expand(s)
    for s in (
        "نسخه 4.7 نرم{Z}افزار Image Inspector منتشر شد",
        "کد سفارش شما A7X-91352 است",
        "برای ورود به سیستم از Google Chrome استفاده کنید",
        "قیمت این گوشی 1200 دلار است",
        "جلسه با تیم Marketing ساعت 14:30 است",
        "فایل report.pdf را دانلود کنید",
        "ایمیل خود را در قسمت Email وارد کنید",
        "شماره پرواز IR 742 به مقصد استانبول است",
        "باتری لپ{Z}تاپ Lenovo تا ۸۵ درصد شارژ شد",
        "آدرس سایت www.example.com است",
        "مدل خودرو Toyota Corolla سال 2020 است",
        "رمز عبور باید حداقل 8 کاراکتر باشد",
        "سرعت اینترنت 100 Mbps است",
        "کلید Enter را فشار دهید",
        "پروژه با زبان Python نوشته شده است",
        "دمای هوا 18 درجه سانتی{Z}گراد است",
        "کارت ویزیت شرکت ABC آماده شد",
        "بسته شماره 3 از طریق DHL ارسال شد",
        "وزن بسته ۳ کیلوگرم و کد آن X-55 است",
        "اپلیکیشن Telegram نسخه 10 را نصب کنید",
    )
]

# English base direction with embedded Persian words.
MIXED_LTR: Final[list[str]] = [
    "Welcome to تهران International Fair",
    "The word کتاب means book",
    "Order 42 shipped to شیراز today",
    "Price list for بازار مرکزی",
]

# Output-order suite (ARCHITECTURE §6.3): one line per image, compared code point by
# code point with the engine output.
ORDER_SUITE: Final[dict[str, str]] = {
    "pure_persian": "دانشگاه تهران در مرکز شهر است",
    "persian_ascii_digits": "قیمت 250 تومان است",
    "persian_persian_digits": "قیمت ۲۵۰ تومان است",
    "persian_english_words": "نرم افزار Image Inspector آماده است",
    "persian_punctuation": "سلام، حال شما چطور است؟",
    "persian_zwnj": expand("کتاب{Z}ها را می{Z}خوانم"),
    "persian_number_and_word": "اتاق 12 طبقه B است",
}
