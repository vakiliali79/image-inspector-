# استقرار و فعال‌سازی ذخیره‌سازی امن روی سرور (گام 4 تا 6)

این راهنما نسخهٔ آماده‌شده در فاز 15 را روی سرور شما نصب می‌کند و در پایان، **فقط اگر خودتان
تصمیم بگیرید**، ذخیره‌سازی امن (`STORAGE_ENABLED`) را روشن می‌کند. هیچ‌یک از این کارها انجام
نشده است: کد و این راهنما فقط در محیط آزمایشی آزموده شده‌اند و هیچ اتصالی به سرور شما برقرار
نشده است.

قانون‌های همیشگی:

- **هرگز `docker compose down -v`، `docker volume rm` یا `docker volume prune` اجرا نکنید.**
  داده‌ها در volumeها هستند.
- فایل `.env` و پوشهٔ `secrets/` را هرگز commit نکنید، در پیام‌رسان نفرستید و در خروجی‌ها نشان
  ندهید. پیش از فرستادن هر خروجی برای کسی، آن را نگاه کنید.
- سهم‌های باز کردن مهر OpenBao و توکن root هرگز روی سرور ذخیره نمی‌شوند (همان قانون‌های
  [OPENBAO_FA.md](OPENBAO_FA.md)).
- مرحله‌های «الف» تا «ج» رفتار ربات را برای کاربران تغییر نمی‌دهند؛ ذخیره‌سازی خاموش می‌ماند.
  **مرحلهٔ «د» تصمیم جداگانهٔ شماست.**

## پیش‌نیازها

1. گام‌های 1 تا 3 (OpenBao، توکن‌ها و reaper) طبق [OPENBAO_FA.md](OPENBAO_FA.md) انجام شده
   است و مهر OpenBao باز است:

   ```bash
   docker compose --profile kms exec openbao bao status
   ```

   انتظار: `Initialized true` و `Sealed false`.
2. برنامهٔ کوچک طبق [DEPLOY_MINIAPP_FA.md](DEPLOY_MINIAPP_FA.md) راه افتاده است (سرویس `api`).
3. swap طبق بخش «پیش‌نیازها»ی OPENBAO_FA.md مدیریت شده است.
4. فضای دیسک: `df -h /var/lib/docker` دست‌کم چند گیگابایت فضای آزاد نشان دهد (هر کاربر تا
   2 گیگابایت سهمیه دارد و پشتیبان‌ها 6 روز نگه داشته می‌شوند).

## مرحلهٔ الف: به‌روزرسانی کد و نسخهٔ پشتیبان پیش از شروع

1. commit فعلی را برای بازگشت احتمالی یادداشت کنید:

   ```bash
   cd ~/image-inspector-   # اگر پروژه جای دیگری است، همان مسیر را بگذارید
   git rev-parse HEAD
   ```

2. نام volume دادهٔ ربات را پیدا کنید (معمولاً با `_bot-data` تمام می‌شود):

   ```bash
   docker volume ls --format '{{.Name}}' | grep 'bot-data$'
   ```

   نامی را که دیدید در یک متغیر بگذارید (این نام مثال است؛ نام خودتان را بنویسید):

   ```bash
   VOL=image-inspector-_bot-data
   ```

3. یک نسخهٔ فقط‌خواندنی از دادهٔ فعلی بگیرید (volume را تغییر نمی‌دهد):

   ```bash
   mkdir -p ~/ii-predeploy && chmod 700 ~/ii-predeploy
   docker run --rm --user 0:0 --network none --entrypoint tar \
     -v "$VOL":/d:ro -v ~/ii-predeploy:/out \
     image-inspector:deepseek -czf /out/bot-data.tgz -C /d .
   ls -l ~/ii-predeploy
   ```

   این فایل تنظیمات و شمارنده‌های کاربران را دارد (بدون تصویر). آن را خصوصی نگه دارید و پس
   از اطمینان از درست بودن استقرار (مثلاً یک هفته بعد) پاکش کنید:
   `rm ~/ii-predeploy/bot-data.tgz`.

4. دریافت نسخهٔ جدید و ساخت ایمیج:

   ```bash
   git fetch origin ccr-e53f2e54-nn9xuh
   git checkout ccr-e53f2e54-nn9xuh
   git pull --ff-only origin ccr-e53f2e54-nn9xuh
   docker compose build bot
   ```

5. اجرای نسخهٔ جدید با همان تنظیمات قبلی (هنوز بدون گروه خواندن و بدون ذخیره‌سازی):

   ```bash
   docker compose up -d bot api
   docker compose ps
   docker compose logs --tail 20 bot
   ```

   انتظار: هر دو سرویس `running`؛ ربات مثل قبل پاسخ می‌دهد. این نسخه migration تازه‌ای ندارد.

## مرحلهٔ ب: گروه خواندن پایگاه داده (`DATA_READ_GID`)

نگه‌دارندهٔ کلید (key holder) در کانتینر و کاربر جداگانه (10003) اجرا می‌شود و فقط باید جدول
کلیدهای روزانه را بخواند. با این تنظیم، پوشهٔ داده `2710` و فقط فایل‌های پایگاه داده `0640` در
گروه 10020 می‌شوند. پوشهٔ `blobs/` همچنان `0700` و فقط برای ربات است.

1. در `.env` این خط را بگذارید (اگر خط خالی `DATA_READ_GID=` هست، همان را کامل کنید):

   ```bash
   DATA_READ_GID=10020
   ```

2. ربات و API را دوباره بسازید تا تنظیم را بخوانند (هر دو باید همین مقدار را داشته باشند؛
   compose آن را از `.env` به هر دو می‌دهد):

   ```bash
   docker compose up -d bot api
   ```

3. بررسی مجوزها:

   ```bash
   docker compose exec bot python -c 'import os,stat,glob; [print(oct(stat.S_IMODE(os.stat(p).st_mode)), f"{os.stat(p).st_uid}:{os.stat(p).st_gid}", p) if os.path.exists(p) else print("-", p) for p in ["/app/data","/app/data/blobs"]+sorted(glob.glob("/app/data/image_inspector.sqlite3*"))]'
   ```

   انتظار:

   ```
   0o2710 10001:10020 /app/data
   0o700 10001:10001 /app/data/blobs        (اگر هنوز وجود ندارد، خط آن «-» است)
   0o640 10001:10020 /app/data/image_inspector.sqlite3
   0o640 10001:10020 /app/data/image_inspector.sqlite3-shm
   0o640 10001:10020 /app/data/image_inspector.sqlite3-wal
   ```

## مرحلهٔ ج: نگه‌دارندهٔ کلید (key holder)

1. در گام 8 راهنمای OpenBao، فایل `secrets/kms_credential` مال کاربر 10001 شد. از این گام به بعد
   فقط key holder و ابزار بازیابی آن را می‌خوانند (از راه گروه 10040)، و ربات و API هیچ دسترسی‌ای
   به آن ندارند:

   ```bash
   sudo chown root:10040 secrets/kms_credential
   sudo chmod 0440 secrets/kms_credential
   ls -ln secrets
   ```

   انتظار برای این فایل: `-r--r----- 1 0 10040`. فایل `reaper_token` دست نمی‌خورد.

   از این پس فرمان تمدید دستی توکن (OPENBAO_FA.md) همچنان با `sudo cat` کار می‌کند؛ key holder
   هم خودش روزی یک‌بار آن را تمدید می‌کند.

2. اجرای key holder (سرویس یک‌بارهٔ `storage-init` مالک و مجوز volumeهای سوکت و پشتیبان را
   درست می‌کند و تمام می‌شود):

   ```bash
   docker compose --profile kms --profile storage up -d keyholder
   docker compose --profile kms --profile storage ps -a
   docker compose --profile storage logs --tail 10 keyholder
   ```

   انتظار: `storage-init` با `Exited (0)`؛ `keyholder` با `running`؛ در لاگ `keyholder_started`.
   در همین رویداد `dontdump` باید `true` باشد. `locked` اگر `true` باشد یعنی حافظهٔ کلیدها قفل
   شده است؛ اگر `false` بود، کار متوقف نمی‌شود ولی swap را طبق پیش‌نیازها بررسی کنید.

   تا وقتی ذخیره‌سازی خاموش است، key holder کلیدی ندارد و کاری نمی‌کند؛ این طبیعی است.

3. بررسی جداسازی (هیچ‌یک نباید دسترسی داشته باشد):

   ```bash
   docker compose exec bot ls /run/secrets      # انتظار: No such file or directory
   docker compose exec api ls /run/secrets      # انتظار: No such file or directory
   docker compose exec bot id                   # انتظار: groups=10001,10020,10030
   ```

## مرحلهٔ د: روشن کردن ذخیره‌سازی (فقط با تصمیم خودتان)

با روشن شدن ذخیره‌سازی، ربات تصویر اصلی و نسخه‌های مشتق را رمزشده نگه می‌دارد. تاریخچه،
«حذف‌شده‌های اخیر» (30 روز)، پاک‌سازی، پشتیبان روزانه (6 روز) و برون‌بری فعال می‌شوند. پیش از این
مرحله، بخش «محدودیت‌ها» در انتها را بخوانید.

1. در `.env`:

   ```bash
   STORAGE_ENABLED=true
   ```

   (`DATA_READ_GID=10020` از مرحلهٔ ب باید سر جایش باشد؛ در production بدون آن ربات شروع نمی‌شود
   و پیام روشن می‌دهد.)

2. ربات و API را دوباره بسازید:

   ```bash
   docker compose up -d bot api
   docker compose logs --tail 30 bot | grep -E 'storage_|keyholder|error'
   docker compose --profile storage logs --tail 10 keyholder
   ```

   انتظار در لاگ ربات: `storage_started` با `"bootstrapped":true` (فقط بار اول). اگر
   `storage_maintenance_mode` دیدید، ربات هر دقیقه دوباره تلاش می‌کند؛ بخش «عیب‌یابی» را ببینید.

3. آزمون دستی در تلگرام (با یک تصویر ساختگی، نه رسید واقعی):
   - تصویر را برای ربات بفرستید؛ گزارش می‌آید.
   - در برنامهٔ کوچک، «تاریخچه»: تصویر دیده می‌شود و باز می‌شود.
   - تصویر را حذف کنید: در «حذف‌شده‌های اخیر» دیده می‌شود؛ بازگردانید؛ دوباره حذف و این بار
     «پاک کردن برای همیشه» را بزنید.
   - «فضای ذخیره و تنظیمات»: مقدار فضای مصرف‌شده نشان داده می‌شود.

4. فردای آن روز (بعد از ساعت `ROLL_TIME_UTC`، پیش‌فرض 00:00 به وقت UTC):

   ```bash
   docker compose logs --since 24h bot | grep -E 'storage_roll|backup_taken|backup_failed|storage_alert'
   docker compose --profile kms logs --since 24h reaper | grep -c kms_reaper_pass
   docker compose exec bot ls -l /app/backup/sets
   ```

   انتظار: `storage_roll` و `backup_taken`، بدون `backup_failed` یا `storage_alert`؛ و دست‌کم یک
   فایل `.iibk` در فهرست.

## بعد از هر ری‌استارت سرور یا OpenBao

1. مهر OpenBao را با دو سهم باز کنید (OPENBAO_FA.md).
2. کار دیگری لازم نیست: key holder هر 30 ثانیه دوباره به OpenBao وصل می‌شود و ربات هر دقیقه از
   حالت نگه‌داری بیرون آمدن را امتحان می‌کند. تا آن موقع ربات پیام «حالت نگه‌داری» می‌دهد، تصویر
   تازه نمی‌پذیرد (کاربر باید بعداً دوباره بفرستد) و داده‌های ذخیره‌شده دست نمی‌خورند. برای بررسی:

   ```bash
   docker compose logs --since 10m bot | grep -E 'storage_started|storage_maintenance_mode'
   ```

## بازیابی از پشتیبان

فقط وقتی لازم است که دادهٔ ربات آسیب دیده یا از دست رفته باشد ([RECOVERY.md](RECOVERY.md)). مهر
OpenBao باید باز باشد.

```bash
docker compose exec bot ls -l /app/backup/sets          # جدیدترین فایل .iibk را انتخاب کنید
docker compose --profile storage stop bot api keyholder
docker compose --profile kms --profile restore run --rm restore --set /app/backup/sets/NAME.iibk
```

به‌جای `NAME.iibk` نام کامل فایل را بگذارید. کد خروج و معنای آن:

- `0`: بازیابی شد. همهٔ حذف‌ها و پاک‌سازی‌هایی که بعد از پشتیبان انجام شده بودند دوباره اعمال
  شده‌اند. سپس:

  ```bash
  docker compose --profile kms --profile storage up -d keyholder
  docker compose up -d bot api
  ```

- `3`: رد شد (مثلاً پشتیبان بیش از 6 روز عمر دارد یا OpenBao مهرشده است). پیام را بخوانید؛ چیزی
  تغییر نکرده است.
- `4`: بررسی پشتیبان شکست خورد و چیزی جایگزین نشد؛ پشتیبان قبلی را امتحان کنید.

تصویرهایی که بعد از آخرین پشتیبان فرستاده شده‌اند بازنمی‌گردند (حداکثر حدود یک روز).

## بازگشت به حالت قبل

- **خاموش کردن ذخیره‌سازی** (داده‌ها پاک نمی‌شوند): در `.env` مقدار `STORAGE_ENABLED=false`، سپس

  ```bash
  docker compose up -d bot api
  docker compose --profile storage stop keyholder
  ```

  تصویرهای ذخیره‌شده رمزشده باقی می‌مانند و تا روشن شدن دوباره در دسترس نیستند. اگر ذخیره‌سازی
  بیش از چند روز خاموش بماند، کلیدهای روزانهٔ قدیمی طبق برنامه نابود می‌شوند و تصویرهای قدیمی‌تر
  از آن دیگر باز نمی‌شوند (همان تضمین حذف).
- **برگرداندن گروه خواندن**: `DATA_READ_GID=` (خالی) و `docker compose up -d bot api`؛ فایل‌های
  پایگاه داده دوباره `0600` می‌شوند. فقط وقتی ذخیره‌سازی خاموش است این کار را بکنید.
- **برگرداندن کد**: commit یادداشت‌شده در مرحلهٔ الف:

  ```bash
  git checkout COMMIT
  docker compose build bot
  docker compose up -d bot api
  ```

  این فاز migration تازه‌ای نداشته است، پس پایگاه داده با نسخهٔ قبلی سازگار است.
- نسخهٔ `~/ii-predeploy/bot-data.tgz` فقط برای حالت اضطراری است. برای برگرداندن آن با من یا
  یک فرد فنی هماهنگ کنید و volume را پاک نکنید.

## عیب‌یابی

| نشانه | معنا | کار لازم |
|---|---|---|
| ربات شروع نمی‌شود: `STORAGE_ENABLED in production needs DATA_READ_GID` | مرحلهٔ ب انجام نشده | `DATA_READ_GID=10020` در `.env` |
| `keyholder_alert` با `kind` برابر `db_unreadable` | key holder پایگاه داده را نمی‌خواند | مرحلهٔ ب را بررسی کنید (مجوزها)؛ تا آن موقع کلیدی نمی‌دهد و چیزی را خالی فرض نمی‌کند |
| `storage_maintenance_mode` پیاپی | key holder کلید ندارد | مهر OpenBao؛ لاگ key holder؛ مالک و مجوز `secrets/kms_credential` (مرحلهٔ ج) |
| `kms_reaper_unavailable` | مهر OpenBao بسته است | باز کردن مهر |
| `backup_failed` یا `storage_alert` | مشکل پشتیبان یا دفتر حذف | لاگ را نگه دارید و به OPERATIONS.md §2 مراجعه کنید؛ چیزی را دستی پاک نکنید |

## محدودیت‌ها (پذیرفته‌شده یا در انتظار تصمیم شما)

- **از دست رفتن کامل سرور یعنی از دست رفتن داده‌ها**: کلیدها و پشتیبان‌ها روی همین سرورند و
  هدف پشتیبان بیرونی (off-site) راه‌اندازی نشده است (یافتهٔ F-1، تصمیم با شما).
- برنامهٔ کوچک در تلگرام واقعی (Android، iOS، Desktop) آزموده نشده است؛ لطفاً روی گوشی خودتان
  بررسی کنید. روی گوشی‌های با 4 هستهٔ پردازنده یا کمتر، جلوهٔ شیشه‌ای برای سرعت بیشتر بدون blur
  نمایش داده می‌شود.
- آزمون با تصویرهای واقعی (دقت، هزینه و فضای هر تصویر) انجام نشده است.
- استخراج متن هرگز به‌تنهایی تراکنش مالی ثبت نمی‌کند؛ هر ثبت به تأیید صریح شما نیاز دارد.
