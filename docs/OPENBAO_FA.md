# راه‌اندازی OpenBao (KMS خودمیزبان) روی سرور

این راهنما گام‌های 1 تا 3 برنامهٔ KMS را روی سرور خودتان اجرا می‌کند: OpenBao، سیاست‌ها و
توکن‌های محدود، و فرایند جداگانهٔ نابودی کلیدها (reaper). **ذخیره‌سازی (`STORAGE_ENABLED`) خاموش
می‌ماند** و ربات و برنامهٔ کوچک مثل قبل کار می‌کنند. نگه‌دارندهٔ کلید (key holder) در گام 4
اضافه می‌شود.

هیچ بخشی از این راهنما دادهٔ فعلی (`bot-data`) یا فایل `.env` را تغییر نمی‌دهد. هیچ‌وقت
`docker compose down -v` اجرا نکنید.

## چه چیزی ساخته می‌شود

| سرویس | کار | دسترسی |
|---|---|---|
| `openbao-init` | یک‌بار در هر شروع: مالک و مجوز دو volume را درست می‌کند | بدون شبکه |
| `openbao` | OpenBao 2.7.3 (مجوز MPL-2.0)، ایمیج با digest ثابت | بدون شبکه؛ فقط سوکت Unix |
| `reaper` | هر 5 دقیقه کلیدهای روزانه‌ای را که زمان نابودی‌شان رسیده حذف می‌کند | بدون شبکه؛ uid 10002 |

- ارتباط فقط از راه سوکت Unix در volume `openbao-run` است. گروه سوکت 10010 است و فقط
  key holder و reaper عضو آن‌اند. ربات و API عضو این گروه نیستند (آزموده شده: اتصال رد می‌شود).
- هیچ پورتی منتشر نمی‌شود. شنوندهٔ TCP روی `127.0.0.1` فقط درون فضای شبکهٔ خود کانتینر
  OpenBao است (Raft به آن نیاز دارد) و از بیرون در دسترس نیست.
- این سرویس‌ها در پروفایل `kms` هستند: `docker compose up -d` معمولی آن‌ها را اجرا نمی‌کند.
  همهٔ فرمان‌های این راهنما `--profile kms` دارند.
- مهر و موم (seal) از نوع Shamir است: 3 سهم، با آستانهٔ 2. بعد از هر بار شروع OpenBao (مثلاً
  پس از ری‌استارت سرور) باید دو سهم را دستی وارد کنید.

## قانون‌های طلایی

- **سهم‌های باز کردن مهر (unseal shares) و توکن root هرگز روی سرور ذخیره نمی‌شوند**: نه در
  فایل، نه در `.env`، نه در volume، نه در Git، نه در پیام‌رسان یا ایمیل.
- سه سهم را جدا از هم نگه دارید (مثلاً: کاغذ در خانه، مدیر رمز عبور شخصی، و یک جای امن دیگر).
  با هر دو سهم می‌شود مهر را باز کرد. **اگر دو سهم از سه سهم گم شوند، همهٔ داده‌های رمزشده
  برای همیشه از دست می‌روند.**
- توکن root فقط برای همین جلسهٔ راه‌اندازی است و در پایان باطل می‌شود (گام 10).
- از `-format=json > فایل` یا `tee` برای خروجی `init` استفاده نکنید.

## پیش‌نیازها

1. Docker و Docker Compose v2 (همان که ربات با آن اجرا می‌شود).
2. **swap**: OpenBao 2.7 حافظه را قفل (mlock) نمی‌کند، پس کلیدها ممکن است به swap نوشته شوند.
   بررسی کنید:

   ```bash
   swapon --show
   ```

   اگر چیزی نشان نداد، swap ندارید و کاری لازم نیست. اگر swap دارید، یکی از این دو را انتخاب
   کنید (تصمیم با شماست، چون روی کل سرور اثر دارد):
   - خاموش کردن: `sudo swapoff -a` و سپس خط swap را در `/etc/fstab` با `#` غیرفعال کنید؛
   - یا swap رمزشده (روش آن به توزیع لینوکس شما بستگی دارد).

## گام‌ها

همهٔ فرمان‌ها در پوشهٔ پروژه اجرا می‌شوند.

1. دریافت نسخهٔ جدید:

   ```bash
   cd ~/image-inspector-   # اگر پروژه جای دیگری است، همان مسیر را بگذارید
   git fetch origin ccr-e53f2e54-nn9xuh
   git checkout ccr-e53f2e54-nn9xuh
   git pull --ff-only origin ccr-e53f2e54-nn9xuh
   ```

2. ساخت ایمیج برنامه (reaper از همین ایمیج استفاده می‌کند) و دریافت ایمیج OpenBao:

   ```bash
   docker compose build bot
   docker compose --profile kms pull openbao
   ```

   ایمیج OpenBao با digest ثابت در `compose.yaml` آمده است؛ اگر digest جور نباشد، دریافت
   شکست می‌خورد.

3. اجرای OpenBao:

   ```bash
   docker compose --profile kms up -d openbao
   docker compose --profile kms ps -a
   ```

   باید `openbao-init` با `Exited (0)` و `openbao` با `running` دیده شود. سپس:

   ```bash
   docker compose --profile kms exec openbao bao status
   ```

   انتظار: `Initialized false` و `Sealed true`. (کد خروج 2 برای حالت مهرشده طبیعی است.)

4. مقداردهی اولیه (فقط یک‌بار در عمر سرور):

   ```bash
   docker compose --profile kms exec openbao bao operator init -key-shares=3 -key-threshold=2
   ```

   خروجی، 3 سهم (`Unseal Key 1` تا `3`) و یک `Initial Root Token` را **فقط روی صفحه** نشان
   می‌دهد (این خروجی در لاگ Docker ذخیره نمی‌شود). سه سهم را همین حالا جداگانه یادداشت کنید.
   توکن root را تا گام 6 لازم دارید. بعد از یادداشت کردن:

   ```bash
   clear
   ```

   و scrollback پنجرهٔ ترمینال/SSH را هم پاک کنید (در بیشتر برنامه‌ها: منوی Edit/Terminal ←
   Clear Scrollback).

5. باز کردن مهر، با دو سهم مختلف (هر بار یک سهم؛ ورودی نمایش داده نمی‌شود):

   ```bash
   docker compose --profile kms exec openbao bao operator unseal
   docker compose --profile kms exec openbao bao operator unseal
   ```

   بعد از اولی: `Sealed true` و `Unseal Progress 1/2`؛ بعد از دومی: `Sealed false`.

6. گذاشتن توکن root در یک متغیر پوسته (نمایش داده نمی‌شود و در history نمی‌ماند):

   ```bash
   read -rs ROOT
   ```

   توکن را paste کنید و Enter بزنید.

7. فعال کردن Transit و نوشتن دو سیاست:

   ```bash
   printf '%s' "$ROOT" | docker compose --profile kms exec -T openbao sh /openbao/setup/setup.sh configure
   ```

   انتظار: `transit enabled; policies ii-keyholder and ii-reaper written`

8. ساخت دو توکن محدود، مستقیم در فایل (چیزی روی صفحه چاپ نمی‌شود):

   ```bash
   umask 077
   mkdir -p secrets
   printf '%s' "$ROOT" | docker compose --profile kms exec -T openbao sh /openbao/setup/setup.sh token keyholder > secrets/kms_credential
   printf '%s' "$ROOT" | docker compose --profile kms exec -T openbao sh /openbao/setup/setup.sh token reaper > secrets/reaper_token
   docker compose --profile kms exec -T openbao sh /openbao/setup/setup.sh check keyholder < secrets/kms_credential
   docker compose --profile kms exec -T openbao sh /openbao/setup/setup.sh check reaper < secrets/reaper_token
   ```

   انتظار برای اولی: `policies: [ii-keyholder]`، برای دومی: `policies: [ii-reaper]`، و برای هر
   دو `period: 2592000` و `orphan: true`. پوشهٔ `secrets/` در `.gitignore` است و هرگز commit
   نمی‌شود. سپس مالک و مجوز فایل‌ها (هر کانتینر فقط فایل خودش را می‌خواند):

   ```bash
   sudo chown 10001:10001 secrets/kms_credential
   sudo chown 10002:10002 secrets/reaper_token
   sudo chmod 0400 secrets/kms_credential secrets/reaper_token
   chmod 0700 secrets
   ls -ln secrets
   ```

   (اگر با کاربر root کار می‌کنید، `sudo` لازم نیست.)

   در گام 4، مالک `secrets/kms_credential` به `root:10040` و مجوزش به `0440` تغییر می‌کند تا فقط
   key holder و ابزار بازیابی آن را بخوانند ([DEPLOYMENT_FA.md](DEPLOYMENT_FA.md)، مرحلهٔ ج).

9. اجرای reaper:

   ```bash
   docker compose --profile kms up -d reaper
   docker compose --profile kms logs --tail 5 reaper
   ```

   انتظار: `kms_reaper_started` و سپس `kms_reaper_pass` با `"failed":0`.

10. باطل کردن توکن root و پاک کردن متغیر:

    ```bash
    printf '%s' "$ROOT" | docker compose --profile kms exec -T openbao sh /openbao/setup/setup.sh revoke-root
    unset ROOT
    ```

    انتظار: `root token revoked`.

11. بررسی نهایی:

    ```bash
    git status --short          # نباید secrets/ را نشان دهد
    docker compose ps           # ربات و API مثل قبل در حال اجرا
    ```

## بعد از هر ری‌استارت سرور یا OpenBao

OpenBao مهرشده بالا می‌آید. تا وقتی مهر باز نشده، reaper هر 5 دقیقه رویداد
`kms_reaper_unavailable` ثبت می‌کند و کاری انجام نمی‌دهد (ربات تا گام 4 به OpenBao وابسته نیست).
مهر را با دو سهم باز کنید:

```bash
docker compose --profile kms exec openbao bao operator unseal
docker compose --profile kms exec openbao bao operator unseal
```

(بعد از گام 4، تا باز شدن مهر، ذخیره‌سازی در حالت نگه‌داری می‌ماند؛ جزئیات در [DEPLOYMENT_FA.md](DEPLOYMENT_FA.md).)

## تمدید توکن‌ها

هر دو توکن «دوره‌ای» هستند: اگر 30 روز تمدید نشوند، باطل می‌شوند. reaper توکن خودش را روزی
یک‌بار تمدید می‌کند؛ key holder هم بعد از گام 4 همین کار را می‌کند. **تا گام 4، توکن key holder
را کسی تمدید نمی‌کند**؛ اگر بیش از 3 هفته تا گام 4 مانده است، آن را دستی تمدید کنید:

```bash
sudo cat secrets/kms_credential | docker compose --profile kms exec -T openbao sh /openbao/setup/setup.sh renew
```

انتظار: `renewed; valid for 2591999 seconds` (عدد نزدیک به این).

## بازیابی: ساختن توکن root تازه

برای کارهایی مثل ساختن دوبارهٔ یک توکن باطل‌شده (مثلاً اگر سرور بیش از 30 روز خاموش بود)،
یک توکن root موقت با دو سهم ساخته می‌شود. این کار فقط از درون کانتینر OpenBao ممکن است، نه از
راه سوکتی که key holder و reaper به آن دسترسی دارند. OpenBao باید مهرش باز باشد.

```bash
read -rs S1   # سهم اول را paste کنید
read -rs S2   # سهم دوم را paste کنید
ROOT=$(printf '%s\n%s\n' "$S1" "$S2" | docker compose --profile kms exec -T openbao sh /openbao/setup/setup.sh new-root)
unset S1 S2
```

حدود 30 ثانیه طول می‌کشد. انتظار: `new root token generated; revoke it when done`. حالا کار
لازم را انجام دهید، سپس حتماً گام 10 را اجرا کنید. برای ساختن دوبارهٔ یک توکن، اول فایل قدیمی
را پاک کنید (مثلاً `sudo rm secrets/reaper_token`)، بعد خط‌های همان توکن را از گام 8 اجرا کنید.

اگر توکنی را دوباره ساختید، سرویس مربوط را ری‌استارت کنید تا فایل تازه را بخواند:
`docker compose --profile kms restart reaper`.

## پشتیبان‌گیری و محدودیت‌ها

- **volume `openbao-data` را در پشتیبانی که بیش از 6 روز نگه داشته می‌شود قرار ندهید.**
  کلیدِ حذف‌شده ممکن است تا فشرده‌سازی Raft در فایل‌های آن بماند؛ پشتیبانِ قدیمی‌تر، کلیدهایی
  را که باید نابود شده باشند نگه می‌دارد و تضمین حذف را می‌شکند.
- **از دست رفتن کامل سرور یعنی شروع با دادهٔ خالی.** کلیدهای OpenBao فقط روی همین سرورند؛ اگر
  دیسک سرور (با `openbao-data`) از بین برود، پشتیبان‌های رمزشدهٔ داده دیگر باز نمی‌شوند. این
  محدودیت برای این محیط توسعهٔ شخصی پذیرفته شده است.
- از دست دادن دو سهم از سه سهم هم همین نتیجه را دارد.
- reaper فقط کلیدهای `ii-e-` را که «حذف‌پذیر» علامت خورده‌اند حذف می‌کند. اگر کلیدی بدون این
  علامت بماند (مثلاً key holder درست بین ساختن و علامت زدن از کار بیفتد)، reaper در هر دور آن را
  با `failed` گزارش می‌کند. چنین کلیدی هرگز استفاده نشده است. برای حذفش یک توکن root موقت
  بسازید (بخش «بازیابی») و سپس:

  ```bash
  printf '%s' "$ROOT" | docker compose --profile kms exec -T openbao sh /openbao/setup/setup.sh mark-deletable
  ```

  این فرمان همهٔ کلیدهای `ii-e-` را حذف‌پذیر می‌کند و تعدادشان را می‌گوید. این کار هیچ کلیدی را
  زودتر حذف نمی‌کند: reaper فقط بر اساس زمانِ ثبت‌شده در نام کلید تصمیم می‌گیرد. سپس root را باطل کنید.
- نابودی کلیدها را reaper روی همین سرور انجام می‌دهد، نه یک ارائه‌دهندهٔ بیرونی. اگر reaper
  متوقف بماند، کلیدهای سررسیده حذف نمی‌شوند (بعد از گام 4، بررسی پشتیبان هشدار
  `kms_destroy_pending` می‌دهد).
- بدون mlock: swap را طبق «پیش‌نیازها» مدیریت کنید.

## آنچه آزموده شد (در محیط آزمایشی، نه روی سرور شما)

- با OpenBao 2.7.3 واقعی و همین `compose.yaml`: مقداردهی 3/2، باز شدن مهر فقط پس از دو سهم،
  سیاست‌ها، توکن‌ها، reaper، باطل کردن root، و ساختن root تازه با دو سهم.
- توکن key holder: ساخت کلید، رمز و بازگشایی با AAD؛ AAD یا متن دست‌کاری‌شده رد می‌شود؛
  export، backup، حذف، فهرست کلیدها، تغییر تنظیمات، ساخت کلید exportable یا از نوع دیگر یا با نام
  دیگر، و ساخت توکن، همه رد می‌شوند (403).
- توکن reaper: فقط فهرست نام کلیدها، و حذف کلیدهایی که نامشان با `ii-e-` شروع می‌شود. هیچ
  تنظیمی را نمی‌تواند تغییر دهد. ساخت، چرخش، trim، خواندن، رمز، بازگشایی، export و backup رد
  می‌شوند (403).
- کلید «بیگانه» (کلیدی با نام دیگر که root ساخته و حتی حذف‌پذیرش کرده): reaper نه می‌تواند
  تنظیمش را تغییر دهد و نه حذفش کند (403)؛ کلید سر جایش می‌ماند.
- key holder هر کلیدی را که می‌سازد همان لحظه «حذف‌پذیر» (`deletion_allowed`) می‌کند؛ فقط
  مقدار `true` برایش مجاز است و نمی‌تواند آن را برگرداند (`false` رد می‌شود).
- کلید سررسیده حذف می‌شود و بازگشایی با آن رد می‌شود؛ کلید با نام نامعتبر یا زمان نابودی بیش از
  60 روز بعد، فوراً حذف می‌شود؛ کلیدهای آینده دست نمی‌خورند.
- key holder واقعی (پروفایل production) روی OpenBao: راه‌اندازی، ساخت 6 کلید روزانه، ذخیره و
  خواندن یک تصویر، پشتیبان؛ ابزار بازیابی با OpenBao بازیابی می‌کند و وقتی OpenBao مهرشده است،
  با پیام روشن رد می‌کند.
- پس از ری‌استارت OpenBao: مهرشده و «در دسترس نیست»؛ پس از باز کردن مهر، کلیدها سر جایشان‌اند.
