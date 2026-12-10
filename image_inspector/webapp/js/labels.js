// Persian labels. GENERATED: the "shared" part must equal the bot's labels
// (image_inspector/review/render.py); tests/test_webapp_static.py checks it.
export const L = /*JSON*/{
 "app": {
  "export_failure": {
   "disk_full": "فضای ذخیره پر است",
   "internal": "خطای داخلی",
   "items_changed": "یکی از موارد حذف شد",
   "restart": "راه\u200cاندازی دوبارهٔ سرور",
   "storage": "خطای ذخیره",
   "too_large": "حجم بیش از سقف مجاز"
  },
  "export_part": {
   "corrected": "متن اصلاح\u200cشده و اصلاحات",
   "images": "تصویر پاک\u200cشده (بدون فراداده)",
   "originals": "تصویر اصلی (با فراداده)",
   "processing": "زمان\u200cها و وضعیت پردازش",
   "raw": "متن استخراج اولیه",
   "records": "رکوردها و دسته\u200cبندی\u200cها",
   "review": "علامت\u200cهای بازبینی و سابقهٔ تغییرات",
   "usage": "مصرف توکن و هزینهٔ برآوردی",
   "versions": "نسخه\u200cهای مقدارها (پردازشگر و شما)"
  },
  "export_status": {
   "building": "در حال ساخت",
   "cancelled": "لغو شد",
   "downloaded": "دانلود\u200cشده",
   "expired": "منقضی شد",
   "failed": "ناموفق",
   "queued": "در صف",
   "ready": "آمادهٔ دانلود",
   "removed": "حذف شد"
  },
  "field_name": {
   "account_number": "شمارهٔ حساب",
   "amount": "مبلغ",
   "balance": "مانده",
   "bank": "بانک",
   "bank_name": "نام بانک",
   "card_number": "شمارهٔ کارت",
   "date": "تاریخ",
   "description": "شرح",
   "fee": "کارمزد",
   "iban": "شبا",
   "payee": "دریافت\u200cکننده",
   "payer": "پرداخت\u200cکننده",
   "reference_number": "شمارهٔ مرجع",
   "terminal": "پایانه",
   "time": "ساعت",
   "tracking_code": "کد پیگیری"
  },
  "field_status": {
   "absent": "موجود نیست",
   "masked": "پوشیده\u200cشده",
   "partial": "ناقص",
   "readable": "خوانا",
   "unreadable": "ناخوانا"
  },
  "job_state": {
   "cancelled": "لغو شد",
   "done": "انجام شد",
   "failed": "ناموفق",
   "interrupted": "متوقف شد",
   "queued": "در صف",
   "running": "در حال پردازش"
  },
  "mark": {
   "incorrect": "نادرست است",
   "reviewed": "بررسی\u200cشده",
   "uncertain": "نامطمئن",
   "unreadable": "ناخوانا"
  },
  "pass_state": {
   "cancelled": "لغو شد",
   "failed": "ناموفق",
   "interrupted": "متوقف شد",
   "not_run": "انجام نشد",
   "ok": "موفق",
   "pending": "در انتظار",
   "skipped": "انجام نشد"
  },
  "processing_status": {
   "low_confidence": "اطمینان پایین",
   "no_financial_info": "بدون اطلاعات مالی",
   "partially_readable": "تا حدی خوانا",
   "readable": "خوانا"
  },
  "review_state": {
   "flagged_incorrect": "نادرست",
   "marked_uncertain": "نامطمئن",
   "marked_unreadable": "ناخوانا",
   "reviewed": "بررسی\u200cشده",
   "unreviewed": "بررسی\u200cنشده"
  },
  "source": {
   "ai_pass1": "استخراج اولیه",
   "ai_pass2": "پردازشگر تصویر",
   "user": "شما",
   "validation": "بررسی خودکار"
  }
 },
 "shared": {
  "finding": {
   "code_changed": "کد تازه یا تغییرکرده",
   "digit_changed": "عدد تازه یا تغییرکرده نسبت به استخراج اولیه",
   "digit_count": "تعداد ارقام نادرست است",
   "direction_without_evidence": "جهت تراکنش بدون شاهد دیداری؛ نامشخص در نظر گرفته شد",
   "iban_fail": "رقم کنترل شبا معتبر نیست",
   "luhn_fail": "رقم کنترل شمارهٔ کارت معتبر نیست",
   "mask_changed": "پوشش ارقام حذف شده است",
   "not_in_pass1": "در استخراج اولیه نیامده است",
   "role_without_evidence": "نقش مبدأ/مقصد بدون شاهد دیداری؛ نامشخص در نظر گرفته شد"
  },
  "kind": {
   "account": "حساب/شبا",
   "card": "کارت",
   "receipt": "رسید",
   "transaction": "تراکنش"
  },
  "reason": {
   "api_auth": "خطای دسترسی به پردازشگر تصویر",
   "api_bad_response": "پاسخ نامعتبر یا ناقص",
   "api_balance": "کمبود اعتبار حساب پردازشگر تصویر",
   "api_network": "خطای شبکه",
   "api_not_configured": "پیکربندی نشدن پردازشگر تصویر",
   "api_rate_limit": "محدودیت تعداد درخواست پردازشگر تصویر",
   "api_refused": "رد درخواست توسط پردازشگر تصویر",
   "api_timeout": "پایان مهلت پاسخ پردازشگر تصویر",
   "api_unavailable": "در دسترس نبودن پردازشگر تصویر",
   "cancelled": "لغو به درخواست شما",
   "limit": "رسیدن به سقف مصرف"
  },
  "value": {
   "account_kind": {
    "account_number": "شمارهٔ حساب",
    "iban": "شبا"
   },
   "account_role": {
    "destination": "مقصد",
    "source": "مبدأ",
    "standalone": "مستقل",
    "unknown": "نقش نامشخص"
   },
   "account_visibility": {
    "full": "کامل",
    "masked": "پوشیده\u200cشده",
    "partial": "ناقص"
   },
   "card_role": {
    "destination": "کارت مقصد",
    "source": "کارت مبدأ",
    "standalone": "کارت مستقل",
    "unknown": "نقش نامشخص"
   },
   "card_visibility": {
    "full": "کامل",
    "masked": "پوشیده\u200cشده",
    "partial": "ناقص"
   },
   "receipt_category": {
    "bill_payment": "پرداخت قبض",
    "card_to_card": "کارت به کارت",
    "deposit": "واریز",
    "other": "سایر",
    "paya": "پایا",
    "pol": "پل",
    "purchase": "خرید/پرداخت",
    "satna": "ساتنا",
    "unknown": "نامشخص",
    "withdrawal": "برداشت"
   },
   "transaction_type": {
    "bill_payment": "پرداخت قبض",
    "card_to_card": "کارت به کارت",
    "deposit": "واریز",
    "fee": "کارمزد",
    "incoming_transfer": "انتقال ورودی",
    "other": "سایر",
    "outgoing_transfer": "انتقال خروجی",
    "purchase": "خرید",
    "unknown": "نامشخص",
    "withdrawal": "برداشت"
   }
  }
 }
}/*END*/;

/** @param {string} group @param {string|null|undefined} key */
export function label(group, key) {
  if (key === null || key === undefined || key === '') return 'نامشخص';
  const table = L.app[group] || L.shared[group];
  return (table && table[key]) || key;
}

/** @param {string} dimension @param {string|null|undefined} value */
export function valueLabel(dimension, value) {
  if (!value) return 'نامشخص';
  return (L.shared.value[dimension] || {})[value] || value;
}
