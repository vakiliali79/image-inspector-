# Image Inspector — Configuration Reference

Status: implemented in Phase 1, extended in Phases 2 and 3 (`image_inspector/config.py`).

Settings come from **environment variables** (names are case-insensitive, no prefix) and,
optionally, from a **secrets directory** with one file per setting, named after the setting
in lower case (for example `/run/secrets/bot_token`). Environment variables take precedence
over secret files. `/run/secrets` is used automatically when it exists.

No `.env` file is read by the application itself. For local runs use `make run` (which
calls `uv run --env-file .env`), or Compose's `env_file`. `.env` is git-ignored;
`.env.example` contains placeholders only, and those placeholders are rejected at startup.

All numeric defaults are **configurable starting values, not measurements** of any VPS.
They will be revisited with real measurements in Phase 7 (`VPS_REQUIREMENTS.md`).

Raw Telegram user IDs appear only in `ALLOWED_USER_IDS` and `ADMIN_USER_IDS`. They are
used for access control only; they are never logged (the startup event logs counts) and
never written to the database.

When validation fails, the application prints the field names and the reasons, never the
values, and exits with code `2`.

## Secrets (required)

| Variable | Type | Default | Rules |
|---|---|---|---|
| `BOT_TOKEN` | secret string | — (required) | Telegram bot token from @BotFather. Must match `<5–20 digits>:<30–64 of A-Z a-z 0-9 _ ->`. Values starting with `REPLACE` (the `.env.example` placeholder) are rejected. Never logged; it is also scrubbed from all log output. |
| `PSEUDONYM_KEY` | secret string | — (required) | Secret key for HMAC-SHA256 user pseudonymisation. At least 32 bytes (UTF-8) and at least 8 distinct characters. Placeholder values are rejected. Must differ from `BOT_TOKEN`. Generate with `python3 -c "import secrets; print(secrets.token_hex(32))"`. Rotating it unlinks all stored pseudonymous data (Phase 2+). |

## Environment and logging

| Variable | Type | Default | Rules |
|---|---|---|---|
| `APP_ENV` | `development` \| `test` \| `production` | `development` | `production` enables stricter combinations (below). The Docker image sets `production`. |
| `LOG_LEVEL` | `DEBUG` \| `INFO` \| `WARNING` \| `ERROR` \| `CRITICAL` (case-insensitive) | `INFO` | `DEBUG` is rejected when `APP_ENV=production`. |
| `LOG_FORMAT` | `json` \| `console` | `json` | `json` writes one JSON object per line. `console` is a readable single-line form with the same redaction. |

## Temporary storage

| Variable | Type | Default | Rules |
|---|---|---|---|
| `TEMP_ROOT` | absolute path | `<system temp dir>/image-inspector` (development and test only) | Must be absolute, must not contain `..`, and must not be a shared system directory (`/`, `/tmp`, `/var`, `/var/tmp`, `/etc`, `/home`, `/app`, …). Must be set explicitly when `APP_ENV=production`. At startup the path must not contain symlinks, must be a directory owned by the running user, and is set to mode `0700`. The Docker image uses `/app/tmp`. |
| `STALE_DIR_MAX_AGE_SECONDS` | integer, 60–86400 | `600` | Entries in `jobs/` and `workers/` older than this are removed by the stale sweep. Must be at least `2 × JOB_TIMEOUT_SECONDS`, so the sweep can never remove a running job's directory. |

## Persistent data

| Variable | Type | Default | Rules |
|---|---|---|---|
| `DATA_DIR` | absolute path | `<working dir>/var/data` (development and test only) | Directory of the SQLite database `image_inspector.sqlite3`. Same path rules as `TEMP_ROOT`. Must be set explicitly when `APP_ENV=production`. Must not be `TEMP_ROOT` or inside it (temp entries are swept), and `TEMP_ROOT` must not be inside it. Created with mode `0700`; the database file has mode `0600`. The Docker image uses `/app/data` (a named volume in Compose). |
| `EVENTS_RETENTION_DAYS` | integer, 1–365 | `30` | `events` rows older than this are pruned. |
| `USAGE_RETENTION_DAYS` | integer, 1–730 | `90` | `user_daily_usage` rows older than this are pruned. |
| `SETTINGS_INACTIVE_DAYS` | integer, 1–3650 | `365` | `user_settings` rows not seen for this long are pruned. |
| `GLOBAL_STATS_RETENTION_DAYS` | integer, 1–3650 | `365` | `global_daily_stats` rows older than this are pruned. |

Pruning runs at start-up and then every hour. "Delete my data" in `/settings` removes a
user's settings, daily usage and events at once.

## Access control

| Variable | Type | Default | Rules |
|---|---|---|---|
| `ALLOWED_USER_IDS` | comma-separated positive integers | empty | Empty = the bot is public. Otherwise only these users (and admins) may use it; others get a polite refusal. At most 10,000 IDs, each below 2^52. |
| `ADMIN_USER_IDS` | comma-separated positive integers | empty | Admins are always allowed and additionally see global counters in `/stats`. Same rules. |

Only private chats are served; messages in groups and channels are ignored.

## Limits and concurrency

| Variable | Type | Default | Rules |
|---|---|---|---|
| `JOB_TIMEOUT_SECONDS` | integer, 5–600 | `60` | Per-image deadline enforced by the worker supervisor (ARCHITECTURE §11). On expiry the worker's whole process group is terminated. |
| `WORKER_COUNT` | integer, 1–32 | `1` | Number of worker processes. Size it from measured RAM per worker (Phase 7). |
| `QUEUE_MAX_SIZE` | integer, 1–1000 | `10` | Jobs that may wait for a worker. Beyond `WORKER_COUNT + QUEUE_MAX_SIZE` jobs in flight, new images are rejected with a "server busy" message. |
| `MAX_FILE_SIZE_MB` | integer, 1–20 | `20` | Upload size limit, checked from Telegram's `file_size` before download and enforced again during download. 20 MB is the Telegram cloud Bot API download limit. |
| `MAX_IMAGE_PIXELS` | integer, 1,000,000–200,000,000 | `40000000` | Decompression-bomb guard: images with more pixels are rejected from the header, before decoding. |
| `MIN_IMAGE_SIDE` | integer, 1–1024 | `32` | Images whose shorter side is smaller are rejected. |
| `RATE_LIMIT_PER_MINUTE` | integer, 1–60 | `5` | Accepted images per user per sliding minute. Each user may also have only one image in progress. |
| `DOWNLOAD_TIMEOUT_SECONDS` | integer, 5–600 | `60` | Deadline for `getFile` plus the download. |
| `SHUTDOWN_GRACE_SECONDS` | integer, 0–300 | `10` | On SIGTERM, in-flight jobs may finish for this long before the workers are terminated. Compose's `stop_grace_period` must be larger (see below). |

## Worker supervision

| Variable | Type | Default | Rules |
|---|---|---|---|
| `WORKER_MAX_JOBS` | integer, 1–100000 | `200` | A worker is replaced (recycled) after this many jobs. |
| `WORKER_RSS_LIMIT_MB` | integer, 64–16384 | `1536` | Resident memory cap, summed over the worker's process group (worker + helpers). Exceeding it terminates the worker. A placeholder, not a measured value. |
| `WORKER_KILL_GRACE_SECONDS` | float, 0.1–30 | `2.0` | Time between SIGTERM and SIGKILL to the worker's process group. |
| `WORKER_START_TIMEOUT_SECONDS` | integer, 1–600 | `60` | A worker that does not report READY in time is killed and restarted (at most 3 consecutive failures per slot, then the slot is disabled). |

## OCR (Phase 3)

See [`docs/phases/PHASE_3.md`](phases/PHASE_3.md) for the engine, models, measurements and the result schema.

| Variable | Type | Default | Rules |
|---|---|---|---|
| `OCR_ENABLED` | boolean | `true` | `false` runs the Phase 2 stub pipeline (metadata only, no text). With `true`, startup fails with exit code 7 (`E_OCR_UNAVAILABLE`) if the library or a model file is missing. |
| `OCR_TESSERACT_LIB` | path | `/opt/tesseract/lib/libtesseract.so.5` | The Tesseract shared library, loaded in each worker through ctypes. |
| `OCR_TESSDATA_DIR` | path | `/opt/tesseract/tessdata` | Must contain `fas.traineddata`, `eng.traineddata` and `osd.traineddata` (checksums in `models/MANIFEST.json`). |
| `OCR_MAX_SIDE` | integer, 1024–8192 | `2560` | Larger images are reduced to this longer side before OCR (boxes are reported in original image coordinates). |
| `OCR_TARGET_LINE_HEIGHT` | integer, 24–96 | `48` | Text is rescaled so that the median line is this many pixels tall (chosen by benchmark). |
| `OCR_ORIENTATION` | boolean | `true` | Detect and correct 90/180/270° page rotation before recognition. |
| `OCR_COMBINE` | boolean | `true` | Second Persian-only pass; a low-confidence word of the main pass is replaced only when the Persian pass is clearly more confident. Roughly doubles recognition time. |
| `OCR_CHECK_MISSED_TEXT` | boolean | `true` | Look for ink no recognised word covers; retry at other scales, then report what remains as `not_recognised` regions. |
| `OCR_CONFIDENT_THRESHOLD` | float, (0, 1] | `0.85` | Words/lines with confidence ≥ this (after rounding to 4 decimals) are `confident`; exactly 0.85 is confident. A disputed digit word and its line are never `confident`. Also the level below which a word triggers re-reading. Approved provisionally; **Tesseract confidence is not a calibrated probability or verified accuracy** (PHASE_3.md §4.2). |
| `OCR_UNREADABLE_THRESHOLD` | float, [0, 1) | `0.60` | Words/lines below are `unreadable` (shown as unreadable, never as text); exactly 0.60 is `low`. Must be lower than `OCR_CONFIDENT_THRESHOLD`. Approved provisionally. |
| `OCR_NORM_SEPARATORS` | boolean | `true` | N2: `٫` (U+066B) → `.` and `٬` (U+066C) → `,` in `text_norm`. Owner-approved default. |
| `OCR_NORM_PERCENT` | boolean | `true` | N3: `٪` (U+066A) → `%` in `text_norm`. Owner-approved default. |
| `OCR_NORM_YEH_KAF` | boolean | `false` | N4: `ي` (U+064A) → `ی`, `ك` (U+0643) → `ک` in `text_norm`. Off by owner decision: genuine Arabic text must not be silently converted. |
| `OCR_NORM_STRIP_MARKS` | boolean | `true` | N5: remove LRM/RLM/ALM marks the engine inserts, in `text_norm` only; `text_raw` is never modified. Owner-approved default. |
| `QUALITY_ENABLED` | boolean | `true` | Phase 4 image quality analysis (blur, exposure, contrast, resolution, rotation, skew, glare, cropping, JPEG quality) in the OCR worker after recognition. Needs `OCR_ENABLED=true`; with OCR disabled no quality analysis runs. Assessment only: it never blocks, approves or creates anything. Thresholds are code constants (`quality/thresholds.py`), not settings (docs/phases/PHASE_4.md §4). |
| `CLASSIFICATION_ENABLED` | boolean | `true` | Phase 5 image classification (document, invoice/receipt, screenshot, poster, handwriting, chart/table, natural photo, or unknown) in the OCR worker after the quality analysis. Rule-based, Pillow only, no model files. Needs `OCR_ENABLED=true`. Advisory only: the type and its score are a heuristic estimate, never proof or approval, and never create or approve a transaction. A failure of the classifier does not affect the OCR or quality results. Rule weights and thresholds are code constants (`classify/rules.py`), not settings (docs/phases/PHASE_5.md). |

## Invalid combinations (rejected at startup)

- `PSEUDONYM_KEY` equal to `BOT_TOKEN`.
- `STALE_DIR_MAX_AGE_SECONDS < 2 × JOB_TIMEOUT_SECONDS`.
- `APP_ENV=production` with `LOG_LEVEL=DEBUG`.
- `APP_ENV=production` without an explicit `TEMP_ROOT`.
- `APP_ENV=production` without an explicit `DATA_DIR`.
- `DATA_DIR` equal to `TEMP_ROOT`, inside it, or containing it.
- An invalid entry in `ALLOWED_USER_IDS` / `ADMIN_USER_IDS` (the error names the variable, not the value).
- `OCR_UNREADABLE_THRESHOLD` greater than or equal to `OCR_CONFIDENT_THRESHOLD`.

## Compose-only variables (`compose.yaml` interpolation)

These are read by Docker Compose, not by the application. They are placeholders to be
sized for the real VPS.

| Variable | Default | Meaning |
|---|---|---|
| `MEM_LIMIT` | `1g` | Container memory limit. |
| `CPUS` | `1.0` | Container CPU limit. |
| `PIDS_LIMIT` | `64` | Maximum number of processes in the container. |
| `TMPFS_SIZE` | `256m` | Size of the tmpfs mounted at `/app/tmp`. |
| `STOP_GRACE_PERIOD` | `30s` | Time Compose waits after SIGTERM before SIGKILL. Must exceed `SHUTDOWN_GRACE_SECONDS` + `WORKER_KILL_GRACE_SECONDS` + 5 s. |

## Process exit codes (`python -m image_inspector`)

| Code | Meaning |
|---|---|
| `0` | Normal shutdown, or `--self-check` passed. |
| `2` | Invalid configuration (the error names the variable, never its value). |
| `3` | Temporary storage (`TEMP_ROOT`) unusable. |
| `4` | Database (`DATA_DIR`) unusable. |
| `5` | Workers could not be started. |
| `6` | `--self-check` failed. |
| `7` | OCR enabled but the Tesseract library or a model file is missing or unreadable (`E_OCR_UNAVAILABLE`). |
