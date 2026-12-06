# Image Inspector — Requirements

Status: Phase 0. IDs are referenced by `ACCEPTANCE_CRITERIA.md` and `ROADMAP.md`.
Priority: **M** = must, **S** = should, **C** = could (v1 if time and resources allow).

---

## 1. Functional requirements

### 1.1 Telegram bot (FR-BOT)

| ID | Requirement | Pri |
|---|---|---|
| FR-BOT-01 | `/start` shows a Persian welcome message that explains capabilities and how to send images (recommends sending as a file). | M |
| FR-BOT-02 | `/help` shows Persian usage help: supported formats, size limit, tips for good photos, privacy statement. | M |
| FR-BOT-03 | `/settings` lets the user change per-user preferences with inline buttons: report detail level (short/full), whether to always attach a TXT file, and whether to include the low-confidence text list. | M |
| FR-BOT-04 | `/stats` shows the user's own anonymous usage counters (images processed, average processing time). The admin additionally sees global counters. No image content appears. | M |
| FR-BOT-05 | Accept images sent as Telegram *photo* and as *document* (file) with an image MIME type. | M |
| FR-BOT-06 | When a compressed photo is received, tell the user that sending as a file gives better OCR. | S |
| FR-BOT-07 | Show a processing status (a "در حال پردازش…" message, edited when finished, plus the `upload_document`/`typing` chat action). | M |
| FR-BOT-08 | Report the queue position when the user's job is waiting. | S |
| FR-BOT-09 | Send the report as Persian text. Split it safely if it exceeds the Telegram 4096-character limit. | M |
| FR-BOT-10 | If the extracted text exceeds a configurable length (default about 1500 characters) attach it as a UTF-8 `.txt` file. | M |
| FR-BOT-11 | Show friendly Persian error messages (unsupported file, too large, timeout, internal error). Never show stack traces. | M |
| FR-BOT-12 | Optional access control: an allow-list of Telegram user IDs and admin IDs in configuration. | M |
| FR-BOT-13 | Per-user rate limit (for example N images per minute) and one active job per user at a time. | M |
| FR-BOT-14 | Reject non-image messages (stickers, video, audio, other documents) with a polite message. | M |
| FR-BOT-15 | Handle albums (media groups) by processing each image separately, up to a configurable cap. | C |

### 1.2 File intake and validation (FR-IN)

| ID | Requirement | Pri |
|---|---|---|
| FR-IN-01 | Allowed formats: JPEG, PNG, WEBP, BMP, TIFF (first frame only). HEIC is optional and later (C). | M |
| FR-IN-02 | Validate by decoding the content (magic bytes plus Pillow decode), not by file name or the MIME type Telegram reports. | M |
| FR-IN-03 | Enforce a maximum file size (default 20 MB, the Bot API limit) before downloading, using the `file_size` Telegram reports. | M |
| FR-IN-04 | Enforce a maximum pixel count to prevent decompression bombs (default 40 MP), and a minimum size (for example 32×32). | M |
| FR-IN-05 | Apply the EXIF orientation, then remove all metadata (including GPS) from the working copy. | M |
| FR-IN-06 | Save temporary files only under a dedicated temp directory, with server-generated random names (never user-supplied names). | M |
| FR-IN-07 | Delete temporary files in a `finally` path. A periodic sweeper also removes leftovers older than N minutes. | M |
| FR-IN-08 | Downscale very large images to a working resolution for analysis (configurable, for example a 2560 px long side for OCR), while quality metrics account for the original resolution. | M |

### 1.3 OCR (FR-OCR)

| ID | Requirement | Pri |
|---|---|---|
| FR-OCR-01 | Recognise printed Persian text. | M |
| FR-OCR-02 | Recognise printed English text. | M |
| FR-OCR-03 | Handle mixed Persian/English images, and mixed lines where feasible. | M |
| FR-OCR-04 | Detect text lines with bounding boxes (quadrilaterals). | M |
| FR-OCR-05 | Group lines into blocks or paragraphs. | M |
| FR-OCR-06 | Produce the RTL reading order for Persian (blocks right-to-left, lines top-to-bottom). English-only blocks read left-to-right. | M |
| FR-OCR-07 | Give each line a recognition confidence in the 0-1 range. | M |
| FR-OCR-08 | Mark lines below a configurable confidence threshold as low confidence. | M |
| FR-OCR-09 | Detect regions that look like text but cannot be read (detected but recognition failed or confidence is very low) and report them as unreadable, with location. | M |
| FR-OCR-10 | Never substitute, autocomplete or "fix" words. Output only what the engine recognised, with marks on uncertain parts. | M |
| FR-OCR-11 | Keep the text in its original language. No translation. | M |
| FR-OCR-12 | Keep text in Unicode *logical* order. Correct any visual-order (reversed) output from the engine. | M |
| FR-OCR-13 | Detect page and text orientation (0/90/180/270) and correct it before recognition. | S |
| FR-OCR-14 | Basic table detection (ruled grids) and row/column text grouping. | C |
| FR-OCR-15 | Best-effort handwriting recognition, always reported as low confidence. | C |
| FR-OCR-16 | When no text is detected, say so clearly. Do not treat it as an error. | M |

### 1.4 Image quality inspection (FR-QA)

Each check produces: `name`, `severity` (none/low/medium/high), `region` (whole image or bounding box), `confidence` (0-1 or an estimate label), `metric values`, `suggestion`.

| ID | Check | Pri |
|---|---|---|
| FR-QA-01 | Blur (general defocus) | M |
| FR-QA-02 | Motion blur (directional), where detectable | S |
| FR-QA-03 | Low resolution (overall, and text height in pixels) | M |
| FR-QA-04 | Low brightness / underexposure | M |
| FR-QA-05 | Overexposure | M |
| FR-QA-06 | Low contrast | M |
| FR-QA-07 | Glare / specular reflections (with regions) | M |
| FR-QA-08 | Noise | S |
| FR-QA-09 | JPEG compression artifacts | S |
| FR-QA-10 | Rotation (90/180/270) | M |
| FR-QA-11 | Document skew (small-angle tilt) | M |
| FR-QA-12 | Perspective distortion | S |
| FR-QA-13 | Cropped text / text touching image edges | M |
| FR-QA-14 | Uneven illumination / shadows | S |
| FR-QA-15 | All results worded as estimates ("probably", "estimated") unless the metric is exact (for example pixel dimensions). | M |

### 1.5 Classification (FR-CLS)

| ID | Requirement | Pri |
|---|---|---|
| FR-CLS-01 | Classify into: document, identity document, invoice, receipt, screenshot, poster/advertisement, handwritten note, table, chart/diagram, product photo, natural photo, other. | M |
| FR-CLS-02 | Give a confidence for the top class, plus up to 2 alternatives when they are close. | M |
| FR-CLS-03 | A rule-based classifier (OCR layout, colour statistics, keywords) is always available as a fallback. | M |
| FR-CLS-04 | An optional local ML classifier (zero-shot image-text model) can be switched on in configuration when the VPS has enough resources. | S |
| FR-CLS-05 | Below a confidence threshold, report "uncertain / other" instead of forcing a label. | M |

### 1.6 Scoring and report (FR-REP)

| ID | Requirement | Pri |
|---|---|---|
| FR-REP-01 | Overall quality score 0-100, built from documented metric sub-scores. | M |
| FR-REP-02 | Text readability score 0-100 (estimate), built from OCR confidence, text pixel height, blur, contrast and the unreadable fraction. Not computed (shown as N/A) when there is no text. | M |
| FR-REP-03 | OCR summary: lines, words, mean/min confidence, low-confidence count, unreadable region count. | M |
| FR-REP-04 | Count of detected quality problems, by severity. | M |
| FR-REP-05 | Every score shows its main contributing factors (explainable). | M |
| FR-REP-06 | Wording keeps OCR confidence separate from transcription accuracy. | M |
| FR-REP-07 | The report is in Persian and RTL-friendly. | M |
| FR-REP-08 | **All digits in the report are ASCII `0-9`**, including numbers taken from OCR text in the normalised view. | M |
| FR-REP-09 | Digit normalisation maps U+06F0–U+06F9 (Persian) and U+0660–U+0669 (Arabic-Indic) to U+0030–U+0039, and leaves every other character unchanged. | M |
| FR-REP-10 | Normalise `٪` (U+066A) to `%` in report-generated numbers. Whether to normalise `٫`/`٬` (Arabic decimal and thousands separators) in OCR text is a configuration decision; default: decimal `٫` → `.`. | M |
| FR-REP-11 | Escape all user/OCR text for Telegram HTML parse mode. | M |
| FR-REP-12 | Mark uncertain OCR text visibly (for example wrap it in `⟦…⟧` or list it under a "نامطمئن" section). | M |

### 1.7 Admin and stats (FR-ADM)

| ID | Requirement | Pri |
|---|---|---|
| FR-ADM-01 | SQLite stores only: user ID (or a salted hash), settings, counters, timestamps, durations, image class, error codes. No images, no OCR text. | M |
| FR-ADM-02 | Health check endpoint or command for monitoring (Phase 8). | S |

---

## 2. Non-functional requirements

### 2.1 Cost and licensing (NFR-LIC)

| ID | Requirement |
|---|---|
| NFR-LIC-01 | No paid AI/OCR/vision APIs at runtime. No outbound calls during inference. |
| NFR-LIC-02 | Every runtime dependency and model has a verified permissive licence (Apache-2.0, MIT, BSD, HPND). **No AGPL/GPL runtime dependencies** (for example no Ultralytics YOLO, no PyMuPDF). |
| NFR-LIC-03 | A licence inventory (`THIRD_PARTY_LICENSES.md`) is kept up to date from Phase 1. |

### 2.2 Performance and resources (NFR-PERF)

Targets are provisional. They will be confirmed against the real VPS specs and measured in Phase 7.

| ID | Requirement |
|---|---|
| NFR-PERF-01 | CPU-only operation. No GPU required. |
| NFR-PERF-02 | Target p50 processing time ≤ 10 s and p95 ≤ 30 s for a typical 12 MP document photo on the *recommended* VPS tier. |
| NFR-PERF-03 | Peak RSS of the analysis worker ≤ 1.5 GB (standard tier) or ≤ 3 GB (with the ML classifier). |
| NFR-PERF-04 | Bounded concurrency: N analysis workers (default 1), bounded queue (default 10). Excess requests are politely rejected. |
| NFR-PERF-05 | Per-image hard timeout (default 60 s), after which the job is cancelled and cleaned up. |
| NFR-PERF-06 | Models are loaded once per worker, not per request. |
| NFR-PERF-07 | The Telegram event loop is never blocked by CPU-bound work. |

### 2.3 Privacy and security (NFR-SEC)

| ID | Requirement |
|---|---|
| NFR-SEC-01 | Original images and OCR text are not stored permanently. Temp files are deleted after each job. |
| NFR-SEC-02 | The bot token comes from an environment variable or a Docker secret. It is never committed or logged. `.env` is git-ignored. |
| NFR-SEC-03 | Logs contain no image content, no OCR text, no file names from users, and no message text. User IDs are pseudonymised (salted hash) in logs. |
| NFR-SEC-04 | Path traversal is impossible: there are no user-controlled paths, and all paths are resolved and checked to be under the temp root. |
| NFR-SEC-05 | Containers run as a non-root user with a read-only root filesystem except temp/data volumes, and `no-new-privileges`. |
| NFR-SEC-06 | Size, pixel, rate and concurrency limits are enforced (see FR-IN, FR-BOT-13, NFR-PERF-04). |
| NFR-SEC-07 | No inbound ports are needed (long polling) unless webhooks are chosen later. |
| NFR-SEC-08 | Dependencies are pinned with hashes, and an image vulnerability scan runs in Phase 8. |
| NFR-SEC-09 | Internal exceptions are logged with a correlation ID. The user sees only a generic message and that ID. |

### 2.4 Reliability and operability (NFR-OPS)

| ID | Requirement |
|---|---|
| NFR-OPS-01 | Structured JSON logs with level, correlation ID, stage timings and error codes. |
| NFR-OPS-02 | Graceful shutdown: finish or cancel in-flight jobs, then clean temp files. |
| NFR-OPS-03 | Auto-restart (`restart: unless-stopped`) and a container health check. |
| NFR-OPS-04 | Configuration via environment variables, validated at startup (fail fast). |
| NFR-OPS-05 | The deployment is isolated in its own Compose project and network, and touches no other VPS service. |
| NFR-OPS-06 | Models are baked into the image or a versioned volume at build time. No runtime downloads. |

### 2.5 Quality and maintainability (NFR-QA)

| ID | Requirement |
|---|---|
| NFR-QA-01 | Python 3.12, type hints, `ruff` lint/format, `mypy` (strict on core modules). |
| NFR-QA-02 | `pytest` automated tests for every phase. Coverage ≥ 80% on pure-logic modules (normaliser, scoring, report, validation). |
| NFR-QA-03 | A golden test image set, synthetic and real, with expected properties. No private images are committed. |
| NFR-QA-04 | Each phase is committed separately and has its own documentation. |

### 2.6 Localisation (NFR-L10N)

| ID | Requirement |
|---|---|
| NFR-L10N-01 | All user-facing strings are Persian and kept in one message catalogue module. |
| NFR-L10N-02 | ASCII digits everywhere in output (see FR-REP-08). |
| NFR-L10N-03 | Mixed RTL/LTR fragments (numbers, English words, percentages) render correctly in Telegram clients. Unicode bidi marks (RLM U+200F / LRM U+200E) are used where needed, and their use is tested. |

---

## 3. Constraints

- Runtime is the user-owned VPS only. Its specs are **not yet known** (see `VPS_REQUIREMENTS.md`).
- Telegram cloud Bot API limits: bots can download files up to 20 MB, messages up to 4096 characters, captions up to 1024 characters.
- Telegram re-compresses files sent as "photo" (long side about 1280 px, or 2560 px in some clients). OCR quality on such images is limited by Telegram, not by the bot.

## 4. Sample report shape (illustrative only)

```
🔎 گزارش بازرسی تصویر

📂 نوع تصویر: رسید خرید (اطمینان تقریبی: 78%)

📊 امتیازها (تخمینی)
• کیفیت کلی تصویر: 64/100
• خوانایی متن: 71/100
  عوامل اصلی: تاری ملایم، بازتاب نور در گوشه بالا

🔤 خلاصه OCR
• خطوط شناسایی‌شده: 14
• میانگین اطمینان OCR: 86% (این عدد دقت واقعی متن نیست)
• نواحی کم‌اطمینان: 3 | نواحی ناخوانا: 1

⚠️ مشکلات (3)
1. تاری — شدت: متوسط — کل تصویر — اطمینان: 0.8
   پیشنهاد: گوشی را ثابت نگه دارید و قبل از عکاسی روی متن فوکوس کنید.
2. بازتاب نور — شدت: زیاد — ناحیه بالا-راست
   پیشنهاد: بدون فلاش و با زاویه کمی مایل عکاسی کنید.
3. متن بریده‌شده در لبه پایین — شدت: کم
   پیشنهاد: کل سند را داخل کادر قرار دهید.

📝 متن استخراج‌شده
فروشگاه نمونه
تاریخ: 1405/09/15
جمع کل: 245,000 ریال
⟦نامطمئن: ...⟧
```
