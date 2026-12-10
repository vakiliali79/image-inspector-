# راه‌اندازی دستی برنامهٔ کوچک (Mini App) روی سرور

این راهنما برای اجرای دستی روی سرور خودتان است. ذخیره‌سازی (`STORAGE_ENABLED`) خاموش می‌ماند،
چون KMS واقعی هنوز وجود ندارد. برنامهٔ کوچک باز می‌شود، ولی بخش‌های داده پیام «ذخیره‌سازی
موقتاً در دسترس نیست» نشان می‌دهند. ربات مثل قبل کار می‌کند.

## پیش‌نیازها

- Docker و Docker Compose v2 روی سرور.
- یک دامنه یا زیردامنه با HTTPS معتبر و یک reverse proxy (مثلاً Nginx یا Caddy) روی خود سرور.
  تلگرام برنامهٔ کوچک را فقط از آدرس `https://` باز می‌کند.
- فایل `.env` فعلی شما بدون تغییر می‌ماند؛ فقط چند متغیر جدید اضافه می‌شود.

## متغیرهای جدید در `.env`

| متغیر | توضیح |
|---|---|
| `WEBAPP_URL` | آدرس عمومی برنامه، با `/app/` در انتها؛ مثلاً `https://app.example.com/app/` |
| `WEBAPP_SECRET` | از روی توکن ربات ساخته می‌شود (گام 3)؛ آن را دستی ننویسید |
| `API_PUBLISH_PORT` | اختیاری؛ پیش‌فرض `8081` (فقط روی `127.0.0.1`) |
| `API_TRUST_FORWARDED_FOR` | اختیاری؛ پیش‌فرض `true` (پشت reverse proxy) |

`PSEUDONYM_KEY` و `ALLOWED_USER_IDS` همان مقدارهای فعلی ربات هستند و تغییری لازم ندارند.

## گام‌ها

1. دریافت نسخهٔ جدید (در پوشهٔ پروژه):

   ```bash
   cd ~/image-inspector-   # اگر پروژه جای دیگری است، همان مسیر را بگذارید
   git fetch origin ccr-e53f2e54-nn9xuh
   git checkout ccr-e53f2e54-nn9xuh
   git pull --ff-only origin ccr-e53f2e54-nn9xuh
   ```

2. ساخت ایمیج:

   ```bash
   docker compose build bot
   ```

3. ساخت `WEBAPP_SECRET` از روی توکن ربات و افزودن آن به `.env` (چیزی روی صفحه چاپ نمی‌شود):

   ```bash
   cp .env .env.backup
   echo >> .env
   docker compose run --rm --no-deps -T --entrypoint python bot -c 'import os,hmac,hashlib;print("WEBAPP_SECRET="+hmac.new(b"WebAppData",os.environ["BOT_TOKEN"].encode(),hashlib.sha256).hexdigest())' >> .env
   grep -c '^WEBAPP_SECRET=' .env
   ```

   خروجی آخر باید `1` باشد. اگر بیشتر بود، خط‌های تکراری `WEBAPP_SECRET` را حذف کنید.
   اگر بعداً توکن ربات را عوض کردید، این گام را دوباره انجام دهید.

4. افزودن آدرس برنامه (دامنهٔ خودتان را بگذارید):

   ```bash
   echo 'WEBAPP_URL=https://app.example.com/app/' >> .env
   ```

5. تنظیم reverse proxy برای دامنه، به سمت `http://127.0.0.1:8081`. نمونه برای Nginx (درون
   بلوک `server` با گواهی TLS):

   ```nginx
   location / {
       proxy_pass http://127.0.0.1:8081;
       proxy_set_header Host $host;
       proxy_set_header X-Forwarded-For $remote_addr;
       access_log off;
   }
   ```

   `access_log off` لازم است، چون لینک دانلود خروجی، توکن یک‌بارمصرف را در آدرس دارد.
   سپس: `sudo nginx -t && sudo systemctl reload nginx`

6. اجرا:

   ```bash
   docker compose up -d
   docker compose ps
   ```

## بررسی

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8081/app/
curl -s https://app.example.com/api/v1/health
docker compose logs --tail=20 api
docker compose logs --tail=20 bot
```

- خط اول باید `200` بدهد.
- دومی تا وقتی ذخیره‌سازی خاموش است `{"status": "unavailable"}` می‌دهد و این عادی است.
- در لاگ ربات رویداد `webapp_menu_button` با `"ok":true` یعنی دکمهٔ منوی تلگرام تنظیم شد.
- در تلگرام، ربات را باز کنید و دکمهٔ «برنامه» کنار کادر پیام را بزنید.

## بازگشت به حالت قبل

```bash
docker compose down
cp .env.backup .env
git checkout 6844189
docker compose build bot
docker compose up -d bot
```

دکمهٔ «برنامه» در تلگرام می‌ماند؛ برای برداشتن آن در BotFather بخش Bot Settings ← Menu Button را
بازنشانی کنید. داده‌های ربات در volume `bot-data` می‌مانند و با این کارها پاک نمی‌شوند. هرگز
`docker compose down -v` نزنید، چون volume داده را پاک می‌کند.
