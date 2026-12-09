# Image Inspector — Requirements

> **Superseded in part (2026-12-09): DeepSeek migration.** The local OCR system (Tesseract,
> image-quality analysis, rule-based classification, the OCR report) is **retired** and has been
> removed from the code. Every image is now analysed by the external DeepSeek vision API
> (`deepseek-flash`), with no OCR and no fallback. Wherever this document describes local-only
> processing, "no paid AI APIs", OCR engines, OCR models or OCR settings, that text is
> history only. The current design is in
> [phases/DEEPSEEK_MIGRATION.md](phases/DEEPSEEK_MIGRATION.md).

Status: Phase 0 (revision 3). IDs are referenced by `ACCEPTANCE_CRITERIA.md` and `ROADMAP.md`.
Priority: **M** = must, **S** = should, **C** = could (v1 if time and resources allow).

---

## 1. Functional requirements

### 1.1 Telegram bot (FR-BOT)

| ID | Requirement | Pri |
|---|---|---|
| FR-BOT-01 | `/start` shows a Persian welcome message that explains capabilities and how to send images (recommends sending as a file). | M |
| FR-BOT-02 | `/help` shows Persian usage help: supported formats, size limit, tips for good photos, privacy statement. | M |
| FR-BOT-03 | `/settings` lets the user change per-user preferences with inline buttons: report detail level (short/full), whether to always attach a TXT file, and whether to include the low-confidence text list. It also offers a "حذف داده‌های من" (delete my data) action (FR-ADM-04). | M |
| FR-BOT-04 | `/stats` shows the user's own usage counters, stored under a pseudonymous key (images processed, average processing time, within the retention window). The admin additionally sees global counters. No image content appears. | M |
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
| FR-IN-07 | The bot process owns each job dir and deletes it after the worker has returned a result or has been confirmed dead (never while a worker may still write to it), including on timeout and crash paths. A startup and periodic sweeper also removes leftovers older than N minutes. | M |
| FR-IN-08 | Downscale very large images to a working resolution for analysis (configurable, for example a 2560 px long side for OCR), while quality metrics account for the original resolution. | M |

### 1.3 OCR (FR-OCR)

| ID | Requirement | Pri |
|---|---|---|
| FR-OCR-01 | Recognise printed Persian text. The capability of any candidate model is verified by measurement in Phase 3, never assumed (see FR-OCR-19). | M |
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
| FR-OCR-12 | All stored and produced text is in Unicode *logical* order. Visual ordering is left to the Telegram client. No component reverses strings, words or characters as a generic RTL fix. An engine whose output is not in logical order is not selected unless a verified, owner-approved visual-to-logical conversion passes the full fixture suite (ARCHITECTURE §6.3). | M |
| FR-OCR-13 | Detect page and text orientation (0/90/180/270) and correct it before recognition. | S |
| FR-OCR-14 | Basic table detection (ruled grids) and row/column text grouping. | C |
| FR-OCR-15 | Best-effort handwriting recognition, always reported as low confidence. | C |
| FR-OCR-16 | When no text is detected, say so clearly. Do not treat it as an error. | M |
| FR-OCR-17 | Each line has two representations: `text_raw` (exact engine output, never modified: no character substitution, digit conversion, Unicode normalisation or inserted control characters) and `text_norm` (derived by the documented rules N0–N4 only; ARCHITECTURE §6.4). | M |
| FR-OCR-18 | `text_norm` preserves ZWNJ (U+200C) and every code point not covered by an enabled, documented rule. Arabic Yeh/Kaf → Persian Yeh/Kaf (N4) is optional and never applied to `text_raw`. | M |
| FR-OCR-19 | Model selection is based on the Phase 3 benchmark (Persian CER/WER, English CER/WER, latency, peak RSS) and on a complete, verified model registry entry (exact name, version, source, checksum, licences, restrictions; TECHNICAL_DECISIONS TD-17). | M |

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
| FR-CLS-04 | An optional local ML classifier (zero-shot image-text model) can be switched on in configuration when the VPS has enough resources, **only** if its exact checkpoint passed verification of code licence, weight licence, usage restrictions and redistribution terms (TD-05). | S |
| FR-CLS-06 | The rules-based classifier works independently, with no ML model or ML runtime installed. | M |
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
| FR-REP-08 | **All digits in the report and in `text_norm` are ASCII `0-9`**, including numbers taken from OCR text. | M |
| FR-REP-09 | Digit normalisation (rule N1, mandatory) maps U+06F0–U+06F9 (Persian) and U+0660–U+0669 (Arabic-Indic) to U+0030–U+0039, and leaves every other character unchanged. It is never applied to `text_raw`. | M |
| FR-REP-10 | Report-generated numbers always use `%` and `.`. In `text_norm`, the Arabic separators `٫`/`٬` (rule N2) and the Arabic percent sign `٪` (rule N3) are converted only if enabled (proposed default: on; owner decision). | M |
| FR-REP-11 | Escape all user/OCR text for Telegram HTML parse mode. | M |
| FR-REP-12 | Mark uncertain OCR text visibly (for example wrap it in `⟦…⟧` or list it under a "نامطمئن" section). | M |
| FR-REP-13 | The report and the TXT attachment show `text_norm`. A clearly labelled raw section in the TXT is optional (default off; owner decision). | M |
| FR-REP-14 | Directional marks (RLM/LRM or isolates) appear only in generated report template text, never in extracted text or the TXT attachment. | M |

### 1.7 Admin and stats (FR-ADM)

| ID | Requirement | Pri |
|---|---|---|
| FR-ADM-01 | SQLite stores only: a pseudonymous user key (`HMAC-SHA256(secret key, user ID)`), settings, counters, timestamps, durations, status and error codes, and image-class counts in *global* aggregates only. It never stores image content, OCR text (raw or normalised), Telegram message text or captions, original filenames, Telegram file IDs, metadata, or raw user IDs (ARCHITECTURE §5.2). | M |
| FR-ADM-02 | Health check endpoint or command for monitoring (Phase 8). | S |
| FR-ADM-03 | Retention is enforced by automatic pruning. Proposed defaults (configurable, owner to confirm): events 30 days; per-user daily usage 90 days; user settings until deletion or 365 days inactive; global daily stats 365 days; logs 14 days; backups 7 daily copies. | M |
| FR-ADM-04 | A user can delete their own settings, usage counters and events immediately (FR-BOT-03). | M |
| FR-ADM-05 | Documentation and UI describe the stored statistics as **pseudonymous**, never as anonymous. | M |

---

### 1.8 Approved capabilities for P7–P15 (2026-12-09; not yet implemented)

> **P7 status (2026-12-09):** FR-STO-01, FR-STO-02, FR-STO-03 and the pass-1 part of
> FR-COST-02 are implemented on the development branch and tested
> ([phases/PHASE_7.md](phases/PHASE_7.md)); **not accepted and not deployed**. Storage is
> off by default and refused in production until P15. The owner's manual acceptance and
> closure step C are still open.

Short statements only. The authoritative definitions are in the architecture plan ("CP") and
the phases in [phases/DELIVERY_PLAN.md](phases/DELIVERY_PLAN.md).

| ID | Requirement | Definition | Phase |
|---|---|---|---|
| FR-STO-01 | Encrypted, per-user storage of exact original images, byte-exact raw extraction, corrected text, structured records and user edits, kept separate. | [CP §3.3, §7](phases/CATEGORIZATION_PLAN.md) | P7 |
| FR-STO-02 | Recently Deleted for 30 days, permanent purge, immediate delete-all, backups deleted at 6 days and cryptographic erasure completed within 7 days of any permanent deletion (including the KMS destruction delay), restores that cannot resurrect deleted data, and failure handling that never extends this deadline; plaintext epoch keys only in a key-holder process with hard lifetime limits, offline operation only while it runs; a daily roll that re-wraps every surviving key atomically and retires the previous epoch key only after commit, so stored history stays readable (CP §7.3, §8.9). | [CP §8](phases/CATEGORIZATION_PLAN.md) | P7 |
| FR-STO-03 | Per-user storage quota (default 2 GB); uploads refused when full; nothing auto-deleted. | [CP §7.5](phases/CATEGORIZATION_PLAN.md) | P7 |
| FR-PROC-01 | Persistent, configurable processing queue with global and per-user concurrency and capacity limits and fair scheduling. | [CP §19.1–§19.2](phases/CATEGORIZATION_PLAN.md) | P8 |
| FR-PROC-02 | Independent status per image across the stages upload, validation, queue, pass 1, pass 2, persistence, completion; cancellation of queued jobs; defined behaviour for in-flight jobs. | [CP §19.1, §19.4](phases/CATEGORIZATION_PLAN.md) | P8 |
| FR-PROC-03 | Bounded retries with backoff for transient failures only; never for validation or authorization failures. | [CP §19.3](phases/CATEGORIZATION_PLAN.md) | P8 |
| FR-PROC-04 | Idempotency for repeated updates and upload retries; safe concurrent duplicates; duplicate-image policy that avoids accidental duplicate charges. | [CP §19.5](phases/CATEGORIZATION_PLAN.md) | P8 |
| FR-PROC-05 | Crash recovery without loss or corruption of completed results. | [CP §19.7](phases/CATEGORIZATION_PLAN.md) | P8 |
| FR-COST-01 | Per-user daily/monthly limits, optional per-user cost ceilings, global cost and request limits, warnings before limits, safe refusal or queueing. | [CP §20](phases/CATEGORIZATION_PLAN.md) | P8 |
| FR-COST-02 | Every provider request recorded per pass and attempt; missing usage unknown, never zero; versioned USD pricing; estimates labelled. | [CP §9](phases/CATEGORIZATION_PLAN.md) | P7–P9 |
| FR-AI-01 | Second pass for correction, structuring and categorization, never overwriting pass 1 or silently changing financial values. | [CP §3–§5](phases/CATEGORIZATION_PLAN.md) | P9 |
| FR-AI-02 | Provider replaceable through an internal adapter interface. | [CP §23](phases/CATEGORIZATION_PLAN.md) | P9 |
| FR-EDIT-01 | Field-level editing with the AI value kept permanently as version 1, versioned user changes with actor and time, undo/restore, review marks, audit trail, user isolation. | [CP §21](phases/CATEGORIZATION_PLAN.md) | P10 |
| FR-API-01 | Mini App API with `initData` validation, sessions, per-user authorization. | [CP §11](phases/CATEGORIZATION_PLAN.md) | P11 |
| FR-EXP-01 | User-controlled export (JSON and UTF-8 CSV) of selected parts, single records or filtered groups, AI and user values distinguished, raw extraction unchanged. | [CP §22.1](phases/CATEGORIZATION_PLAN.md) | P12 |
| FR-EXP-02 | Exports authorized and user-isolated, temporary private files, expiring download access, no public permanent URLs, sensitive-data protection, "outside our control after download" notice. | [CP §22.2](phases/CATEGORIZATION_PLAN.md) | P12 |
| FR-UI-01 | Complete functional Mini App with the screens, design and performance budget defined in the plan. | [CP §12](phases/CATEGORIZATION_PLAN.md) | P13 |
| FR-SAFE-01 | Extraction, categorization, review and export are never financial authorization; no route or service creates, posts, confirms or settles a transaction. | [CP §13](phases/CATEGORIZATION_PLAN.md) | all |

---

## 2. Non-functional requirements

### 2.1 Cost and licensing (NFR-LIC)

| ID | Requirement |
|---|---|
| NFR-LIC-01 | No paid AI/OCR/vision APIs at runtime. No outbound calls during inference. |
| NFR-LIC-02 | Every runtime dependency and model has a verified permissive licence (Apache-2.0, MIT, BSD, HPND). For models, the code licence, the weight licence, the usage restrictions and the redistribution terms are verified separately for the exact file. **No AGPL/GPL runtime dependencies** (for example no Ultralytics YOLO, no PyMuPDF). |
| NFR-LIC-03 | A licence inventory (`THIRD_PARTY_LICENSES.md`) is kept up to date from Phase 1. |

### 2.2 Performance and resources (NFR-PERF)

Targets are provisional. They will be confirmed against the real VPS specs and measured in Phase 7.

| ID | Requirement |
|---|---|
| NFR-PERF-01 | CPU-only operation. No GPU required. |
| NFR-PERF-02 | Target p50 processing time ≤ 10 s and p95 ≤ 30 s for a typical 12 MP document photo on the *recommended* VPS tier. |
| NFR-PERF-03 | Peak RSS of the analysis worker ≤ 1.5 GB (standard tier) or ≤ 3 GB (with the ML classifier). |
| NFR-PERF-04 | Bounded concurrency: N analysis workers (default 1), bounded queue (default 10). Excess requests are politely rejected. |
| NFR-PERF-05 | Per-image hard timeout (default 60 s), enforced by the supervisor killing the worker's whole process group (SIGTERM, grace, SIGKILL), confirming exit, then cleaning up and replacing the worker. Cancelling an asyncio/executor future does not count as enforcement (ARCHITECTURE §11). |
| NFR-PERF-06 | Models are loaded once per worker, not per request. |
| NFR-PERF-07 | The Telegram event loop is never blocked by CPU-bound work. |
| NFR-PERF-08 | A timed-out or crashed job must leave no running worker or compliant helper process and no temp files behind, and must not affect jobs on other workers. Termination uses `SIGKILL` of the worker's whole process group (helpers additionally carry the chained parent-death signal) and must be confirmed before the job dir is deleted and a replacement worker starts. For ordinary killable processes this is mandatory and verified by Linux tests within the documented termination bound. **Residual limitation:** a process in uninterruptible kernel `D` state cannot be terminated until its kernel I/O operation completes, so `SIGKILL` cannot guarantee its immediate death. In that case the supervisor keeps the worker slot out of service, keeps the job dir until exit is confirmed, and raises an alert (ARCHITECTURE §11.2). |
| NFR-PERF-09 | Under the supported Linux process model (ARCHITECTURE §11.2–11.3: workers spawned and helpers launched as documented, allow-listed compliant helpers, production container with `init: true` and a private PID namespace), when the bot process exits for any reason, all worker and helper processes must be terminated. This happens through the race-safe parent-death chain (L2) in every deployment, plus container PID-namespace teardown (L3) in production. For ordinary killable processes this is mandatory, not best effort: Linux tests without a container and in the production container must show that no worker or helper remains alive within the documented termination bound. A survivor is a containment failure and is not satisfied by a later startup recovery sweep (L4). **Residual limitation:** a process in uninterruptible kernel `D` state receives `SIGKILL` but cannot terminate until its kernel I/O completes; Linux cannot guarantee its immediate termination. Workers are supported on Linux only. |

### 2.3 Privacy and security (NFR-SEC)

| ID | Requirement |
|---|---|
| NFR-SEC-01 | Original images and OCR text are not stored permanently. Temp files are deleted after each job. |
| NFR-SEC-02 | The bot token comes from an environment variable or a Docker secret. It is never committed or logged. `.env` is git-ignored. |
| NFR-SEC-03 | Logs contain no image content, no OCR text, no file names from users, and no message text or captions. User IDs appear only as the pseudonymous HMAC key. Pseudonymised data is still treated as personal data. |
| NFR-SEC-04 | Path traversal is impossible: there are no user-controlled paths, and all paths are resolved and checked to be under the temp root. |
| NFR-SEC-05 | Containers run as a non-root user with a read-only root filesystem except temp/data volumes, and `no-new-privileges`. |
| NFR-SEC-06 | Size, pixel, rate and concurrency limits are enforced (see FR-IN, FR-BOT-13, NFR-PERF-04). |
| NFR-SEC-07 | No inbound ports are needed (long polling) unless webhooks are chosen later. |
| NFR-SEC-08 | Dependencies are pinned with hashes, and an image vulnerability scan runs in Phase 8. |
| NFR-SEC-09 | Internal exceptions are logged with a correlation ID. The user sees only a generic message and that ID. |
| NFR-SEC-10 | `PSEUDONYM_KEY` is a secret (env/Docker secret), never stored in the database, logs or image. |

> **Planned changes (2026-12-09; not yet in force).** NFR-SEC-01, FR-BOT-03 and FR-ADM-04 will
> be replaced when Phase 7 is accepted (encrypted per-user storage, 30-day Recently Deleted,
> delete-all extended to all content and keys, byte-exact raw text, exact original images,
> backups that expire within 7 days and cannot restore deleted content; decision D2 and
> Q1–Q12 approved). NFR-SEC-07 will change
> only in P15 (one authorised HTTPS port behind a reverse proxy for the Mini App API).
> FR-BOT-08 and FR-BOT-13 are extended in P8 (configurable per-user concurrency, default 1;
> fair queue; per-image status). The approved new capabilities are listed in §1.8 and §2.7.
> Until then the current requirements apply. Exact text: [phases/CATEGORIZATION_PLAN.md](phases/CATEGORIZATION_PLAN.md) §16.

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
| NFR-L10N-03 | Mixed RTL/LTR fragments (numbers, English words, percentages) render correctly in Telegram clients. Directional marks are presentation-only (FR-REP-14). Rendering is verified manually on several Telegram clients, and logical-order preservation is verified by automated tests. No bidi library is introduced without verified licence and compatibility. |

### 2.7 Engineering requirements for P7–P15 (2026-12-09)

Assigned to phases in [phases/DELIVERY_PLAN.md](phases/DELIVERY_PLAN.md) ("Engineering
requirements by phase").

| ID | Requirement |
|---|---|
| NFR-ENG-01 | Threat model maintained per phase; consolidated security review before deployment. |
| NFR-ENG-02 | File content validation, MIME verification against content, size limits, decompression-bomb and malformed-image protection. |
| NFR-ENG-03 | Rate limiting and abuse prevention for the bot, the API and exports. |
| NFR-ENG-04 | API authorization and IDOR test suite covering every route. |
| NFR-ENG-05 | Forward-only database migrations with automatic pre-migration backup; rollback by restore; documented recovery. |
| NFR-ENG-06 | Automated security tests and dependency audit in the gate. |
| NFR-ENG-07 | Performance and load tests; queue and worker failure tests. |
| NFR-ENG-08 | Backup and restore drills; deletion-ledger and backup-expiry verification. |
| NFR-ENG-09 | Health checks and monitoring; structured, privacy-safe technical logging (declared events only). |
| NFR-ENG-10 | Disaster-recovery documentation, including external-KMS key management (CP §7.3). |
| NFR-ENG-11 | Separate development, test and production configurations; production refuses test keys and vice versa. |
| NFR-ENG-12 | Dependency pinning with hashes, licence review of every new dependency, a documented security-update process. |
| NFR-ENG-13 | Accessibility, responsive layout, Telegram Android/iOS compatibility and Persian RTL verified. |
| NFR-ENG-14 | Mini App performance budget on a typical Android phone in Telegram's in-app browser ([CP §12.1](phases/CATEGORIZATION_PLAN.md)). |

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
