# Image Inspector — Architecture

> **Superseded in part (2026-12-09): DeepSeek migration.** The local OCR system (Tesseract,
> image-quality analysis, rule-based classification, the OCR report) is **retired** and has been
> removed from the code. Every image is now analysed by the external DeepSeek vision API
> (`deepseek-flash`), with no OCR and no fallback. Wherever this document describes local-only
> processing, "no paid AI APIs", OCR engines, OCR models or OCR settings, that text is
> history only. The current design is in
> [phases/DEEPSEEK_MIGRATION.md](phases/DEEPSEEK_MIGRATION.md).

> **Current system (P7–P14, 2026-12-10).** Since this proposal, the system grew into three
> processes plus external services: the **key holder** (sole holder of epoch keys and the
> KMS credential), the **bot** (Telegram, persistent queue, two passes through the image
> processor, encrypted storage, deletion lifecycle, daily roll, backups) and the **Mini App
> API** (`image_inspector/webapi/`, sessions from Telegram launch data, the read API, edits
> and marks, export, and the Mini App files under `image_inspector/webapp/` served at
> `/app/`). See §13 and [phases/CATEGORIZATION_PLAN.md](phases/CATEGORIZATION_PLAN.md) §7–§14.

Status: Phase 0 proposal (revision 3). Module names and the layout are proposals that Phase 1 will fix in code.

## 1. Architectural principles

1. **Local only.** All inference happens inside our containers. No runtime network calls except to the Telegram Bot API.
2. **Separate I/O from CPU work.** The async Telegram process never runs OCR or OpenCV directly. CPU work runs in dedicated worker processes that a supervisor in the bot process owns and can kill (§11).
3. **Pure core, thin adapters.** Analysis modules take a decoded image array and return typed results (dataclasses or Pydantic models). They do not know about Telegram, so they can be tested offline.
4. **Pluggable engines.** OCR and classification sit behind interfaces, so the benchmark candidates (RapidOCR/ONNX Runtime, PaddleOCR, Tesseract; rules, optional ML classifier) can be swapped through configuration. No engine or model is selected until the measurements and licence checks of Phases 3 and 5 are complete.
5. **Explainability by construction.** Every score is computed from named metrics that are stored in the result object and shown in the report.
6. **Ephemeral content.** Images and text live only in memory and in a per-job temp directory, which the bot process always removes. Only non-content, pseudonymous statistics are persisted (§5).
7. **Text is stored in Unicode logical order. No component reverses strings or characters** (§6.3).

## 2. High-level view

```
                 ┌──────────────────────────────────────────────┐
 Telegram ◄────► │  bot process (asyncio, aiogram 3)            │
 Bot API         │  ├─ routers: /start /help /settings /stats    │
 (long polling)  │  ├─ media handler → intake/validation         │
                 │  ├─ rate limiter + job queue (bounded)        │
                 │  ├─ WorkerSupervisor (deadlines, kill,        │
                 │  │   replace, RSS cap, job-dir cleanup)       │
                 │  ├─ report renderer → message/TXT sender      │
                 │  └─ storage (SQLite: settings, pseudonymous   │
                 │      counters, retention pruning)             │
                 └───────────────┬──────────────────────────────┘
                                 │ Pipe: {job_id, job_dir, settings}
                                 ▼ (N dedicated spawn-context processes,
                                 │  each in its own process group)
                 ┌──────────────────────────────────────────────┐
                 │  analysis worker process (models preloaded)  │
                 │                                              │
                 │  load+sanitize → preprocess → orientation    │
                 │        │                                      │
                 │        ├──► quality analyzers (OpenCV/NumPy) │
                 │        ├──► OCR engine (det → cls → rec)     │
                 │        │      └─► layout & reading order     │
                 │        └──► classifier (rules [+ optional ML])│
                 │                     │                         │
                 │             scoring engine                    │
                 │                     ▼                         │
                 │   InspectionResult (pure data) → Pipe → bot   │
                 └──────────────────────────────────────────────┘
                                 │
                                 ▼
            report engine (Persian text, normalised text view, ASCII digits,
            presentation-only bidi marks, HTML escaping, splitting, TXT) → Telegram
```

Why processes rather than threads: native OCR/CV code cannot be interrupted from another thread, and memory is easier to bound per process. Why a custom supervisor rather than `ProcessPoolExecutor`: see §11.

## 3. Processing pipeline (per image)

| # | Stage | Input → Output | Notes |
|---|---|---|---|
| 0 | Pre-download check | Telegram `file_size`, MIME | Reject if the file is too big or not an image. |
| 1 | Download (bot process) | → `tmp/jobs/<job_uuid>/in.bin` | Streamed to disk with a size cap. The bot process creates the job dir and owns its deletion. |
| 2 | Decode and sanitise (worker) | bytes → RGB `ndarray` | Pillow decode, check `MAX_IMAGE_PIXELS`, `exif_transpose`, drop metadata, first frame only, convert to RGB (alpha flattened on white). Decoding happens in the worker, so a decoder crash cannot take down the bot. |
| 3 | Working copies | → `orig_meta`, `work_img` | Keep original dimensions for the resolution metrics. Downscale to the OCR working size. |
| 4 | Orientation | → rotated image + angle | Phase 3: Tesseract OSD (`osd.traineddata`), 0/90/180/270, plus deskew within ±6° in the line segmenter. |
| 5 | Quality analysis | image + OCR result → `QualityResult` | Phase 4: runs in the worker **after** OCR (stage 6) on the same decoded image, so region checks can use OCR boxes, line heights and the OSD orientation. Schema v1 (PHASE_4.md §3). A failure gives `status: failed`, never a job error. |
| 6 | OCR | image → `[TextLine]` with `text_raw`, box, confidence | Phase 3: own line segmentation, then recognition per line (Tesseract, in-process via ctypes, no temp files). Script detection per line (Persian/Latin/mixed/digits). Result: `OcrResult` schema v1 (PHASE_3.md §4). |
| 7 | Layout | lines → blocks, reading order | Geometric ordering of lines, blocks and segments. No character reordering (§6.3). |
| 8 | Unreadable regions | det boxes + rec conf → `[Region]` | Boxes detected but recognised with very low confidence or empty text. |
| 9 | Text normalisation | `text_raw` → `text_norm` | Documented rules only (§6.4). `text_raw` is never modified. |
| 10 | Classification | image + OCR features → `ClassResult` | Rules always run. The ML classifier runs only if enabled and licence-cleared. |
| 11 | Scoring | metrics + OCR stats → scores + factor list | Pure functions, documented weights. |
| 12 | Result | → `InspectionResult` sent over the pipe | Plain data, contains no image. |
| 13 | Report (bot process) | result + user settings → messages + optional TXT | Persian templates, ASCII digits, presentation-only bidi marks, HTML escape, split at 4096 characters. |
| 14 | Cleanup (bot process) | — | The supervisor deletes the job dir only after the worker has returned a result or been confirmed dead (§11). A startup and periodic sweeper are the backstop. |

## 4. Module responsibilities (proposed package layout)

> Phase 3 implemented `ocr/` as: `tesseract_capi.py`, `engine.py`, `segment.py`, `ink.py`, `layout.py`, `script.py`, `normalize.py`, `result.py`, with the worker entry in `pipeline/ocr_pipeline.py` (PHASE_3.md §1). Digit normalisation and `text_norm` live in `ocr/normalize.py` rather than `report/`. The tree below is the Phase 0 proposal.

> **Implementation status (Phase 2):** implemented so far: `config.py`, `logging_setup.py`, `security/` (`pseudonym.py`, `tempfiles.py`, `validation.py`), `report/digits.py`, `bot/` (`app.py`, `handlers.py`, `intake.py`, `limits.py`, `messages_fa.py`), `workers/` (`supervisor.py`, `worker_main.py`, `protocol.py`, `helpers.py`, plus `procutil.py` and `recovery.py`), `pipeline/stub.py` (a stub, not `runner.py`) and `storage/db.py` (stdlib `sqlite3`, not aiosqlite). Additions not in the tree below: `errors.py`, `log_fields.py`, `cli.py`. `compose.yaml` is at the repository root. Layout deviations are listed in [phases/PHASE_2.md](phases/PHASE_2.md) §6. Everything from OCR onwards is future-phase design.

```
image_inspector/
├── config.py            # pydantic-settings: env vars, validation, defaults
├── logging_setup.py     # JSON logs, correlation IDs, redaction filter
├── security/
│   ├── tempfiles.py     # job/worker-scratch dirs under a fixed root, safe cleanup, sweeper
│   ├── validation.py    # size, magic bytes, decode, pixel limits
│   └── pseudonym.py     # HMAC-SHA256 user key derivation (secret key from env/secret)
├── bot/
│   ├── app.py           # Bot/Dispatcher setup, polling, graceful shutdown
│   ├── routers/         # commands.py, media.py, settings.py (incl. delete-my-data), stats.py
│   ├── middlewares.py   # access control, rate limit, error boundary
│   ├── queue.py         # bounded job queue, per-user single-job lock
│   └── messages_fa.py   # all Persian UI strings
├── workers/
│   ├── supervisor.py    # WorkerSupervisor: spawn, dispatch, deadlines, kill, replace, RSS cap
│   ├── worker_main.py   # worker entry: race-safe parent-death setup, setsid, thread caps, model load, job loop
│   ├── protocol.py      # message types over the pipe (READY, JOB, RESULT, ERROR, STOP)
│   └── helpers.py       # the only way to run helper subprocesses: allow-list, timeout, exec launcher (§11.3)
├── pipeline/
│   ├── runner.py        # orchestrates stages and timings (runs inside a worker)
│   └── models.py        # dataclasses: TextLine, Block, QualityIssue, InspectionResult...
├── imaging/
│   ├── io.py            # decode, exif, sanitize, resize
│   └── geometry.py      # boxes, rotation, perspective helpers
├── ocr/
│   ├── base.py          # OcrEngine protocol
│   ├── rapidocr_engine.py / paddle_engine.py / tesseract_engine.py   # benchmark candidates
│   ├── script_detect.py # Persian/Latin/digit classification of strings
│   ├── output_order.py  # engine output-order verification helpers (§6.3); no generic reversal
│   └── layout.py        # line grouping, blocks, geometric RTL/LTR segment ordering, tables
├── quality/
│   ├── blur.py  exposure.py  contrast.py  glare.py  noise.py
│   ├── compression.py  geometry.py (skew/rotation/perspective)
│   ├── cropping.py  illumination.py  resolution.py
│   └── registry.py      # runs all checks, normalises outputs to QualityIssue
├── classify/            # as built in Phase 5 (no ML module: none shipped)
│   ├── classifier.py    # classify(image, ocr, quality) -> ClassificationResult
│   ├── features.py      # numeric pixel/layout/text-count features
│   ├── lexicon.py       # fa/en keyword lexicons (matching-only folding)
│   ├── rules.py         # transparent score table + decision (unknown fallback)
│   └── result.py        # versioned, strictly validated result schema
├── scoring/
│   ├── quality_score.py
│   └── readability.py
├── report/
│   ├── digits.py        # digit normalisation (Persian/Arabic-Indic → ASCII)
│   ├── text_norm.py     # builds text_norm from text_raw using the documented rule set (§6.4)
│   ├── bidi_present.py  # presentation-only directional marks for report template lines
│   ├── render_fa.py     # Persian report templates
│   └── telegram_format.py  # HTML escape, split, TXT attachment builder
└── storage/
    ├── db.py            # SQLite (aiosqlite), migrations
    ├── repo.py          # settings + counters; never content
    └── retention.py     # pruning jobs and per-user deletion
tests/  (mirrors package; fixtures/ with synthetic images and text-order fixtures)
docker/ Dockerfile, compose.yaml, compose.prod.yaml
models/ (build-time populated, git-ignored; MANIFEST.json with verified metadata committed)
docs/
```

## 5. Data model

### 5.1 In-memory result objects (never persisted)

```text
TextLine     : id, polygon[4], bbox, text_raw, text_norm, applied_rules[], confidence,
               script(fa|en|mixed|digits), block_id, order
TextBlock    : id, bbox, line_ids, direction(rtl|ltr), kind(paragraph|table|single)
Region       : bbox, reason(low_conf|unreadable|cropped|glare), confidence
QualityIssue : code, severity(none|low|medium|high), region|None, confidence, metrics{}, suggestion_key
ClassResult  : label, confidence, alternatives[(label, conf)], source(rules|ml|fused)
Scores       : quality(0-100), readability(0-100|None), factors[(name, impact)]
InspectionResult : image_meta(w,h,format,orig_w,orig_h), orientation, issues[], lines[], blocks[],
                   regions[], classification, scores, timings{stage: ms}, engine_versions{}
```

### 5.2 Persistent storage (SQLite): pseudonymous, non-content

> **Planned change (decision D2 approved 2026-12-09; effective only when Phase 7 is accepted).**
> Original images, extracted and corrected text and structured financial records will be
> stored **encrypted at rest** (AES-256-GCM, envelope keys), isolated per user, served only
> through authorised backend endpoints, kept until the user deletes them, held in Recently
> Deleted for 30 days and then purged; delete-all stays immediate. The exact original upload
> (with embedded metadata, never shown) is kept; only metadata-stripped derivatives are
> displayed. Pass-1 text is stored byte-exact; display transforms are presentation-only.
> Deletion relies on **cryptographic erasure** (destroying keys), not on physical overwriting:
> purged items are inaccessible to every application and admin path at once, backup sets
> containing them are deleted at 6 days, and residual bytes become undecryptable within 7
> days through provider-enforced destruction of daily epoch-key versions in an external KMS
> (24-hour destruction delay included; independent of the 30-day master-key rotation and of
> this service's availability; plaintext epoch keys exist only in a key-holder process with
> hard lifetime limits, so a restart during a KMS outage means maintenance, not a longer deadline); a MAC-chained deletion ledger is applied on every restore and
> start, so a backup cannot restore deleted content. The authoritative definition is
> [CATEGORIZATION_PLAN.md](phases/CATEGORIZATION_PLAN.md) §8; it is not restated here. Per-user daily counts: 400 days (removed by delete-all); global
> statistics: 365 days; quota 2 GB per user. Until Phase 7 is accepted,
> everything in this section, including the "Never stored" list and `tests/test_storage.py`,
> remains in force unchanged. Exact replacement text: [CATEGORIZATION_PLAN.md](phases/CATEGORIZATION_PLAN.md) §16.
>
> **P7 implementation status (2026-12-09, development branch, not accepted, not deployed).**
> The design above is implemented behind `STORAGE_ENABLED` (default `false`; refused in
> production until a production KMS adapter exists in P15). With storage off, the bot and
> this section behave exactly as before. Components: `crypto/aead.py` (AES-256-GCM, AAD),
> `kms/` (`KeyManager` adapter and the development/test emulator), `keyholder/` (separate
> process, sole holder of epoch keys and the KMS credential), `storage/migrate.py` and
> `storage/migrations/` (schema v2, forward-only, pre-migration copy kept 6 days),
> `storage/keys.py` (key service, four-phase daily roll, invariant and repair check),
> `storage/vault.py` and `storage/blobs.py` (per-user repository, Recently Deleted, purge,
> delete-all, quota), `storage/ledger.py` (deletion ledger), `storage/backup.py`,
> `storage/offsite.py` and `storage/restore.py` (backups, verifier, restore tool),
> `storage/secure.py` (start-up, maintenance, alerts), `pricing.py` (pricing versions and
> cost estimates). Evidence: [PHASE_7.md](phases/PHASE_7.md); threats:
> [THREAT_MODEL.md](THREAT_MODEL.md); procedures: [OPERATIONS.md](OPERATIONS.md).

**User key.** `user_key = HMAC-SHA256(PSEUDONYM_KEY, telegram_user_id)`. The secret key comes from an environment variable or Docker secret and is never stored in the database or logs.

- This is **pseudonymisation, not anonymisation**. Telegram user IDs come from a small, enumerable space, so anyone who has the key (or a database plus the key) can re-link a `user_key` to a Telegram account. A plain or salted hash with a stored salt would be reversible by brute force, so a keyed HMAC with a secret key is used instead. Even so, all rows keyed by `user_key` are treated as personal data.
- Rotating `PSEUDONYM_KEY` unlinks all existing rows from their users (an emergency measure; per-user settings and counters are lost).
- Admin and allow-list user IDs are kept in configuration as raw IDs, because they are needed for access control. They are not written to the database.

**Tables (proposal):**

```text
user_settings(user_key PK, settings_json, created_day, last_seen_day)
user_daily_usage(user_key, day, images, total_ms, errors)        -- per-user daily counters
events(id, ts, user_key, duration_ms, status, error_code)        -- short-lived diagnostics
global_daily_stats(day PK, images, errors, total_ms, class_counts_json, status_counts_json)
                                                                  -- no user identifier
```

`events` deliberately has **no image class**, so a sensitive class (for example "identity document") is never linked to a pseudonymous user. Class counts exist only in `global_daily_stats`.

**Never stored** (database, logs, or files that outlive a job): image bytes or thumbnails, OCR text (raw or normalised), Telegram message text or captions, original filenames, Telegram `file_id`/`file_unique_id`, EXIF/metadata, usernames, first/last names, chat titles.

**Retention and deletion** (defaults are configurable and pending owner confirmation):

| Data | Default retention | Deletion mechanism |
|---|---|---|
| `events` | 30 days | Daily pruning job (also run at startup) |
| `user_daily_usage` | 90 days | Daily pruning job |
| `user_settings` | Until the user deletes it, or 365 days after `last_seen_day` | Pruning job; user deletion |
| `global_daily_stats` | 365 days | Daily pruning job |
| Application logs | 14 days (rotation) | Log rotation (Phase 8) |
| SQLite backups | 7 daily backups (rotation) | Backup rotation. Pruned or deleted rows disappear from backups once the older backups rotate out (at most 7 days). |
| Temp job files | Duration of one job | Supervisor cleanup plus sweeper (stale > 10 min) |

**User-initiated deletion:** a "حذف داده‌های من" (delete my data) button in `/settings` deletes that user's `user_settings`, `user_daily_usage` and `events` rows immediately. `global_daily_stats` is unaffected because it holds no identifier.

## 6. OCR, text order and text representations

### 6.1 Detection and recognition (hypotheses to benchmark)

> **Phase 3 outcome** (details and numbers: `docs/phases/PHASE_3.md`): Tesseract 5.3.4 with `tessdata_fast` 4.1.0 `fas+eng` was selected (pending owner approval). The PP-OCR Arabic models contain every Persian letter and digit but cannot emit ZWNJ and did not return logical order. Detection is the project's own line segmentation (`ocr/segment.py`: binarisation, deskew, XY-cut into columns, line bands), because Tesseract's page layout fragmented and dropped Persian lines; each line is recognised separately (single-line mode), with Tesseract's page layout as fallback. Combination strategy (b) was implemented: a second `fas`-only reading on Persian-dominant lines replaces Latin misreadings and very uncertain words. Boxes are axis-aligned rectangles, not quadrilaterals. The text below is the Phase 0 plan, kept for reference.

- **Detection**: a text-line detector returns line quadrilaterals. Candidates: the PP-OCR detection models (run through RapidOCR/ONNX Runtime or through PaddleOCR) and Tesseract's own layout analysis.
- **Recognition (hypothesis, not a confirmed capability)**: an Arabic-script recognition model *may* recognise Persian adequately. This is unverified. Phase 3 must first check, for each exact candidate model:
  - that its character dictionary contains the Persian-specific letters (`پ چ ژ گ ک ی`), the Persian digits `۰–۹`, and how it handles ZWNJ (U+200C);
  - its measured Persian and English CER/WER on our fixtures.
  Tesseract's Persian (`fas`) model is an equal candidate, not merely a fallback.
- **Combination strategy** (only if two recognisers are used; decided by measurement in Phase 3): (a) run both models on every crop and pick by confidence and script plausibility, or (b) run one model first and re-run only uncertain or mostly-Latin crops.
- No engine, model or strategy is chosen until the Phase 3 benchmark report exists and the model registry entries are verified (`TECHNICAL_DECISIONS.md` TD-03, TD-17).

### 6.2 Reading order (geometry)

- Group lines into rows by vertical overlap. Within a block, order lines top-to-bottom.
- Order blocks by column, right-to-left when the page is Persian-dominant, otherwise left-to-right. Phase 3: "dominant" is decided by **word** count (ties → RTL), not letter count, because a Persian sentence can contain more Latin letters than Persian ones ("فایل report.pdf را دانلود کنید").
- When the detector splits one visual line into several segments, segments are concatenated by **geometry**: for an RTL (Persian-dominant) line, right-to-left by x position, except that consecutive segments forming one LTR run (Latin words or numbers) keep their left-to-right order inside that run. This orders whole *segments*. It never reverses characters inside a segment. Phase 3: with per-line recognition the segments are Tesseract's words; the engine's word order is kept unless the Arabic-script words of a mixed line are evidently out of right-to-left position order, in which case the line's words are re-sequenced by this rule (`ocr/engine.py` `bidi_order`).

### 6.3 Logical vs visual order (bidirectional text)

- **Logical order** is the order in which characters are typed and stored in Unicode strings: for "قیمت 250 تومان" the code points are ق ی م ت, space, 2 5 0, space, ت و م ا ن.
- **Visual order** is the left-to-right arrangement of glyphs on screen *after* a renderer applies the Unicode Bidirectional Algorithm (UAX #9). On screen the Persian words run right-to-left while "250" still reads left-to-right.
- **Rule:** every string the system stores or produces (`text_raw`, `text_norm`, report text, TXT attachment) is in logical order. Turning logical order into visual order is the job of the Telegram client.
- **No generic reversal.** No component reverses a string, a word or a character sequence as an "RTL fix". Naive reversal corrupts embedded numbers and Latin words (for example "250" would become "052").
- **Engine output-order verification (Phase 3).** For every candidate engine/model, a fixture suite of known strings (pure Persian, Persian with ASCII and Persian digits, Persian with embedded English words, punctuation, ZWNJ) is rendered to images, recognised, and compared code point by code point with the ground truth. Outcomes:
  - The output is in logical order → the engine is usable as-is.
  - The output is not in logical order → the engine is **not selected** unless a complete visual-to-logical conversion, which handles LTR runs, numbers and mixed lines, is specified, passes the whole fixture suite, and is approved by the owner. Such a conversion would be the only ordering step, documented as normalisation rule N0 (§6.4). It is never a plain reversal.
- **Presentation-only directional marks.** Telegram decides each paragraph's base direction itself (clients differ). The report renderer may insert RLM (U+200F) or LRM (U+200E), or isolates (U+2066–U+2069) if testing shows clients support them, **only into report template text it generates** (labels, numbers with units, percentages). It never inserts them into `text_raw`, `text_norm`, the extracted-text section of the report, or the TXT attachment, so copied text stays clean. Which marks to use is decided by the Phase 6 rendering test on real clients.
- **Libraries.** No bidi or text-shaping library is selected. Any library (for example `python-bidi`) may be introduced only after its exact version, licence, Python 3.12 compatibility and maintenance status are verified and recorded, and the owner agrees.

### 6.4 Two text representations

| | `text_raw` | `text_norm` |
|---|---|---|
| Definition | Exactly the code points returned by the OCR engine for that line or segment | Derived from `text_raw` by the documented rules below, applied in order |
| Modified? | **Never.** No character substitution, no digit conversion, no Unicode normalisation (no NFC/NFKC), no inserted control characters | Only by the rules listed. `applied_rules[]` records which rules fired |
| Digits | As recognised (may contain Persian or Arabic-Indic digits) | ASCII `0–9` only |
| Used for | Diagnostics and a clearly labelled "raw" section at the end of the TXT attachment (owner decision 2026-12-09: always included, verbatim) | The report and the TXT attachment (also as a verbatim labelled section) |
| Lifetime | In memory for one job; never persisted or logged | Same |

Normalisation rules for `text_norm` (applied in this order):

| Rule | Mapping | Status |
|---|---|---|
| N0 | Visual-to-logical conversion | Only if Phase 3 proves it is needed for the selected engine and the owner approves (§6.3). Otherwise it does not exist. **Phase 3: does not exist** (Tesseract returns logical order). |
| N1 | Persian digits U+06F0–U+06F9 and Arabic-Indic digits U+0660–U+0669 → U+0030–U+0039 | **Mandatory** |
| N2 | Arabic decimal separator `٫` (U+066B) → `.`; Arabic thousands separator `٬` (U+066C) → `,` | Optional. **On by default (owner decision, Phase 3)** |
| N3 | Arabic percent sign `٪` (U+066A) → `%` | Optional. **On by default (owner decision, Phase 3)** |
| N4 | Arabic Yeh `ي` (U+064A) → Persian Yeh `ی` (U+06CC); Arabic Kaf `ك` (U+0643) → Persian Kaf `ک` (U+06A9) | Optional. **Off by default (owner decision, Phase 3)**: genuine Arabic text is not converted. Never applied to `text_raw` |
| N5 | Remove the directional marks LRM (U+200E), RLM (U+200F) and ALM (U+061C) that the engine inserts | Added in Phase 3. **On by default (owner decision)**. Never applied to `text_raw` |

Every code point not covered by an enabled rule is preserved unchanged. This includes ZWNJ (U+200C), ZWJ (U+200D), diacritics (harakat), tatweel (U+0640), Alef Maksura (U+0649), punctuation, whitespace and Latin text. No dictionary, spell-checking or language-model correction is ever applied.

### 6.5 Confidence tiers

Configurable thresholds (`OCR_CONFIDENT_THRESHOLD`, `OCR_UNREADABLE_THRESHOLD`), **approved provisionally** in Phase 3 and to be calibrated in Phase 7. Tesseract confidence is not a calibrated probability or verified accuracy. Comparisons are "≥" on values rounded to 4 decimals; a word whose digits disagree between two independent readings (`disputed`) is at most "low", and so is its line (PHASE_3.md §4.2):
- `≥ 0.85` confident;
- `0.60–0.85` low confidence (shown and marked);
- `< 0.60` or empty → unreadable region (the text is not shown as fact).

## 7. Quality analysis design (metric → method)

Phase 4 implementation (Pillow only, TD-04): see the table at the end of this section and PHASE_4.md. The table below is the original plan.

| Check | Method (OpenCV/NumPy, original plan) | Output nature |
|---|---|---|
| Blur | Variance of Laplacian plus Tenengrad, normalised by image size. Also computed on text regions when OCR boxes exist. | Estimate |
| Motion blur | FFT spectrum anisotropy / directional gradient energy ratio | Estimate, lower confidence |
| Resolution | Pixel dimensions, median text line height in px (from OCR boxes) | Exact (dimensions) / estimate (text) |
| Brightness / under- / overexposure | Luminance mean, percentiles, clipped-pixel fractions (≤ 2 / ≥ 253) | Measured, then thresholded |
| Contrast | RMS contrast, p95–p5 spread, local contrast in text regions | Measured |
| Glare | Bright, low-saturation connected components in HSV, filtered by area. Gives regions. | Estimate with regions |
| Noise | Robust noise σ (median absolute deviation of a Laplacian/high-pass) | Estimate |
| JPEG artifacts | 8×8 blockiness metric plus JPEG quantisation table quality estimate when available | Estimate |
| Rotation | Orientation detection (engine-dependent) / text line orientation | Model confidence |
| Skew | Dominant angle of OCR line boxes (median), Hough lines fallback | Measured angle |
| Perspective | Largest quadrilateral contour (page) corner angles / line convergence | Estimate |
| Cropped text | OCR boxes within k px of an image edge, and partial page contour touching edges | Estimate with regions |
| Uneven illumination | Large-kernel background estimate (morphological / Gaussian), variance across tiles | Estimate |

Thresholds live in a single configuration file with references. They are calibrated in Phase 7 on the test set.

**As implemented in Phase 4** (`image_inspector/quality/`, thresholds in `quality/thresholds.py`):

| Check | Method | Not applicable when |
|---|---|---|
| Content (blank) | p99 − p1 on a 128 px copy (sensor noise averages out) | — |
| Blur | Re-blur ratio (Crété-Roffet et al. 2007) on the whole image and on the OCR text region rescaled to ~32 px line height | blank |
| Exposure | Luminance mean and p1/p99; overexposure needs clipped highlights | blank (a dark blank frame is also underexposed) |
| Contrast | p99 − p1 spread; not reported again when exposure already explains it | blank |
| Resolution | Exact short side; median OCR line height | — |
| Rotation | Tesseract OSD from the OCR stage | no OCR, no text, OSD unsure |
| Skew | Projection-profile search ±20° on a local-contrast ink mask, inside the page if one is visible | blank, no text, not text-like |
| Glare | Saturated low-saturation blobs (HSV) on a cell grid, compared with the page background; regions | blank, not text-like, background near white |
| Cropping | OCR words at an edge with ink cut by the edge; page region (light page on darker surround) running off a side; regions | blank, not text-like |
| JPEG quality | IJG quality from the luminance quantisation table, read during decoding | not JPEG |

Deferred (PHASE_4.md §2.3): motion blur, noise, perspective, uneven illumination, 8×8 blockiness.

## 8. Classification design

**As built in Phase 5 (docs/phases/PHASE_5.md):** the rules classifier only, in `image_inspector/classify/` (Pillow and stdlib; no model file, no ML runtime). It runs in the OCR worker after the quality analysis, on the same decoded image, and reads the OCR and quality results. Labels: `document`, `invoice_receipt`, `screenshot`, `poster`, `handwriting`, `chart_table`, `photo`, `unknown` (the owner's eight categories; FR-CLS-01's twelve are merged as PHASE_5.md §1 lists). Setting `CLASSIFICATION_ENABLED` (default `true`). A classifier exception gives `status: failed` and never affects the OCR or quality results. **No ML classifier is shipped** (TD-05: no checkpoint was approved); the design below is kept for a later, owner-approved decision, and the result's `mode` field is reserved for it.

- **Rules (always on, no ML dependency)**: features are text area ratio, line count, line regularity, column structure, aspect ratio, colourfulness, edge density, a UI-like flat-colour ratio (screenshots), ruled-line grid detection (tables), and keyword lexicons in Persian and English (for example `فاکتور`, `جمع کل`, `رسید`, `invoice`, `total`, `کارت ملی`, `شماره ملی`). A transparent score table produces label confidences. The rules classifier must meet its acceptance criteria with no ML model or ML runtime installed.
- **ML (optional, config `CLASSIFIER=rules|ml`, default `rules`)**: a zero-shot image-text model (for example a CLIP-family checkpoint) whose image encoder is exported to ONNX, with text-prompt embeddings precomputed at build time. **No checkpoint is selected.** A checkpoint may be used only after the verification in `TECHNICAL_DECISIONS.md` TD-05 and TD-17 (code licence, weight licence, usage restrictions, redistribution terms). The code licence of a project does not automatically cover its pretrained weights. If no checkpoint passes, the ML classifier is not shipped.
- **Fusion** (only when ML is enabled): weighted combination. Keyword evidence may override the ML label for document subtypes (invoice/receipt/ID).
- Confidence below the threshold → `other / uncertain`.

## 9. Scoring design

- **Quality score** = 100 − Σ (weight_i × penalty_i), where each penalty_i ∈ [0, 1] comes from a calibrated piecewise-linear mapping of metric i. The result is clamped to 0-100. The top 3 penalties are listed as factors.
- **Readability score** (only if text is detected) = a weighted blend of: mean OCR confidence (length-weighted), the fraction of lines above the confidence threshold, the text-height adequacy, the blur and contrast sub-scores inside text regions, and a penalty for the unreadable-area fraction and cropped text.
- Both are labelled "تخمینی" (estimate). The report states that OCR confidence ≠ accuracy.
- **As implemented in Phase 6** (PHASE_6.md §2): the penalties come from the Phase 4 issue severities. Each issue costs low 5, medium 15, high 30 or critical 60 points; a possible issue costs half; a detected blank image costs 100. This replaces separate per-metric mappings, so a score never drops for a problem the report does not list. Readability = 100 − [50·(1 − mean confidence) + 30·(1 − share of confident lines) + 20·unreadable fraction + half of each text-related issue penalty]. The weights are not calibrated on real images (Phase 7).

## 10. Report engine and digits

- `digits.normalize_digits(s)` uses `str.translate` with a 20-entry table (Persian ۰–۹ and Arabic-Indic ٠–٩ → 0–9). It is idempotent and leaves every other code point unchanged (property-tested). It is used to build `text_norm` (rule N1) and as a final pass over generated report text. It is never applied to `text_raw`.
- All numbers generated by the report are formatted through a single `fmt_num()` helper (ASCII digits, optional `,` thousands separator, `%` sign), so Persian digits cannot enter through locale formatting.
- Directional marks: §6.3 (presentation only, template text only).
- Telegram HTML mode: escape `<`, `>`, `&` in all dynamic text. Long extracted text goes into a UTF-8 `.txt` attachment (no BOM) with a short header. The extracted text is `text_norm`. A raw section is included only if enabled (§6.4).
- **As implemented in Phase 6** (PHASE_6.md §1, §3):
  - `report/model.py` builds a typed `Report` from the frozen stage results, without modifying them.
  - `report/layout.py` escapes, applies the final digit pass, splits messages and builds the TXT.
  - `bot/report_fa.py` holds the Persian wording.
  - There is no `fmt_num()` helper: numbers use `str`/`round`, and the final `normalize_digits` pass over every rendered line guarantees ASCII digits (tested on all snapshots).
  - The TXT ends with two verbatim sections, `text_norm` then `text_raw` (owner decision 2026-12-09). They are written without the digit pass or any other processing, so the raw section keeps the engine output exactly.

## 11. Worker isolation, timeouts, termination and cleanup

### 11.1 Why `asyncio.wait_for` + `ProcessPoolExecutor` is not enough (Python 3.12)

- `asyncio.wait_for(loop.run_in_executor(pool, fn, job), timeout)` only cancels the **asyncio wrapper** future. The underlying `concurrent.futures.Future` cannot be cancelled once it is running (`Future.cancel()` returns `False`). The worker process keeps running the native OCR/OpenCV call to completion, holding CPU, RAM and the job's files, while the bot believes the job is gone.
- In Python 3.12, `ProcessPoolExecutor` has no public API to terminate one running task or one worker. `shutdown(cancel_futures=True)` cancels only *pending* work items and does not stop running ones. Killing a worker through private attributes (`_processes`) is unsupported. If any worker dies abruptly, the executor is marked broken (`BrokenProcessPool`) and every other in-flight job fails too.
- `max_tasks_per_child` (3.11+, requires a non-`fork` start method) recycles workers between tasks. It does nothing for a task that is stuck.
- Python 3.14 adds `ProcessPoolExecutor.terminate_workers()` / `kill_workers()` (to be re-verified against the 3.14 documentation if an upgrade is considered). These act on the whole pool, so they would also abort unrelated jobs, and they are not available on 3.12.
- In-process mechanisms cannot interrupt native code: thread-based timeouts cannot stop a C call, and a `SIGALRM` handler runs only when the interpreter regains control.
- Third-party pools with timeouts (for example `pebble`) are not introduced. Their licence and compatibility would need verification first, and the required supervisor is small.

**Conclusion:** the only reliable way to stop a running native operation is to kill the operating-system process that runs it, together with any child processes it started.

### 11.2 Chosen design: `WorkerSupervisor` with dedicated worker processes

**Workers**
- N long-lived worker processes are created with `multiprocessing.get_context("spawn")`. They are never forked from the multi-threaded asyncio process. On Linux the Python 3.12 default start method is `fork`, so the context is set explicitly.
- The supervisor records `expected_parent_pid = os.getpid()` **in the bot process before spawning** and passes it to the worker as an explicit argument. The worker must not derive it from `os.getppid()` at start-up: by then the parent may already have died and the worker may have been re-parented.
- Workers are spawned only from the bot's long-lived main (event-loop) thread. On Linux, the parent-death signal fires when the *thread* that created the child exits, not only when the whole parent process exits, so spawning from a short-lived thread would kill workers early.
- **Race-safe start-up sequence** (Linux), executed as the very first statements of the worker entry function, before importing OCR/CV libraries or loading models:
  1. `prctl(PR_SET_PDEATHSIG, SIGKILL)`;
  2. **immediately afterwards** check `os.getppid() == expected_parent_pid`. If it does not match, the parent exited before step 1 took effect and no death signal will ever arrive, so the worker calls `os._exit()` at once (no cleanup handlers, no model loading).

  The comparison is against the exact expected PID, not against `1`: inside a container with an init process, or under a subreaper, an orphan is re-parented to that process, not to PID 1. Python code still runs before step 1 (interpreter start-up and the `spawn` bootstrap, which re-imports the main module). That code must stay light and side-effect-free, because the window cannot be closed fully; it can only be detected right after it ends. Step 2 is what makes the sequence race-safe.
- Then the worker:
  3. calls `os.setsid()`, which makes it the leader of a new session and process group (PGID = worker PID). Helper subprocesses stay in this group (§11.3);
  4. writes its PGID and its process start time (from `/proc/self/stat`) to `tmp/workers/<worker_id>/pgid`, for the startup sweep (§11.3, L4);
  5. sets thread-count limits (`OMP_NUM_THREADS`, ONNX/OpenCV thread settings) and points `TMPDIR` at its own scratch dir `tmp/workers/<worker_id>/`;
  6. loads its models, then sends `READY`.
- Each worker processes one job at a time. It receives `{job_id, job_dir, settings}` over a `multiprocessing` Pipe and returns `RESULT` (plain data) or `ERROR` (error code only).

**Supervisor (in the bot process)**
- Waits for pipe messages without blocking the event loop (`loop.add_reader` on the connection's file descriptor, or a dedicated waiter thread; chosen in Phase 2).
- Tracks a monotonic deadline per job (default 60 s), independent of any future cancellation.
- Monitors each worker's resident memory (from `/proc/<pid>/status`, summed over the process group) and its liveness.
- **Termination sequence**, triggered by a deadline overrun, an RSS cap breach, a protocol error or shutdown:
  1. `SIGTERM` to the worker's process group (`os.killpg`);
  2. wait for a grace period (default 2 s);
  3. `SIGKILL` to the process group;
  4. `join()` the worker and confirm that it has exited and that no process remains in its group;
  5. close the pipe;
  6. delete the job dir and the worker's scratch dir;
  7. **only then** spawn a replacement worker, so killed and new workers never hold models in RAM at the same time;
  8. tell the user (Persian timeout or error message with a correlation ID).
- **Crash handling:** an unexpected worker exit (for example a segfault in a native decoder) fails only that worker's job. The same cleanup and replacement follow. Other workers are unaffected, unlike a broken `ProcessPoolExecutor`.
- **Recycling:** after `WORKER_MAX_JOBS` jobs, or if idle RSS exceeds a soft threshold, the worker gets a graceful `STOP`. The termination sequence follows if it does not exit within the grace period.
- **Job-dir ownership:** the bot process creates each job dir and is the only deleter. It deletes it only after the worker has returned or been confirmed dead, so a still-running worker never writes into a deleted or reused directory. Job IDs are random UUIDs and are never reused.
- **Shutdown:** stop accepting jobs, wait for in-flight jobs up to a shutdown grace period, then apply the termination sequence to every worker and clean all dirs.
- **Startup:** the sweeper deletes any `tmp/jobs/*` and `tmp/workers/*` left by a previous crash before workers start.

**Outer backstops**
- Compose `mem_limit`, `cpus` and `pids_limit` bound the whole project, which limits how much of the VPS a supervisor bug can consume.
- Container lifecycle (L3 in §11.3).
- **Residual limitation: `D` state.** A process in uninterruptible kernel sleep (`D` state, rare, I/O-bound) receives `SIGKILL` but cannot terminate until its kernel I/O operation completes. Linux offers no way to guarantee its immediate death. If termination is not confirmed within the termination bound, the supervisor keeps that worker slot out of service, does not delete or reuse the job dir, logs an alert (process state, no content), and keeps checking. Cleanup and replacement follow only once the exit is confirmed. Temp files on tmpfs make this unlikely (R-26).

**Alternative kept as a configuration option:** `WORKER_MODE=per_job` starts a fresh worker process for every job and kills it afterwards. Kill semantics are the same, but models load per job. It may suit very-low-RAM tiers. Its cost is measured in Phase 7.

### 11.3 Helper subprocess containment

A worker may run helper programs as subprocesses, for example the `tesseract` CLI if the Tesseract engine is used through a command-line wrapper. **The parent-death signal is not inherited across `fork`.** Killing a worker, whether by the supervisor, by a crash, or by `PR_SET_PDEATHSIG` after the bot dies, therefore does not by itself kill the helpers. An orphaned helper is re-parented to the container's init or a subreaper and keeps running. Containment is built from four layers:

**Rules for launching helpers**
- Helpers are started only through a single worker-side wrapper (`workers/helpers.py`). Ad-hoc `subprocess` or `os.system` calls are forbidden (a test scans the code).
- The wrapper never uses `start_new_session=True`, `process_group=…`, `setsid` or `shell=True`, so the helper inherits the worker's process group. `preexec_fn` is not used, because Python documents it as unsafe in multi-threaded processes and workers run native thread pools.
- Only allow-listed helper executables may run. They must not daemonise, must not change their own process group or session, and must not be set-user-ID, set-group-ID or carry file capabilities (any of these would clear an inherited parent-death signal or escape the group). This is verified per binary when it is adopted (Phase 3 for Tesseract).
- Every helper call has its own timeout, shorter than the job deadline. On expiry the wrapper kills the helper.
- Helpers are launched from the worker's main thread only (same thread rule as §11.2).

**Layer L1: shared process group (supervisor alive).** Helpers share the worker's PGID. Every supervisor termination sends `SIGTERM`/`SIGKILL` with `os.killpg` to the whole group, so worker and helpers die together on timeout, RSS cap breach, recycling and shutdown. A process group stays valid while any member is alive, even after its leader has exited.

**Layer L2: chained parent-death signal (any worker death, including bot death).** Each helper is started through a small exec launcher: a minimal interpreter invocation run in isolated mode, with no third-party imports. The launcher repeats the race-safe sequence of §11.2 for its own parent:
1. receive `expected_parent_pid` (the worker's PID) as an argument;
2. `prctl(PR_SET_PDEATHSIG, SIGKILL)`;
3. verify `os.getppid() == expected_parent_pid`, else `os._exit()`;
4. `os.execv()` the allow-listed helper binary.

The parent-death signal setting survives `execve` (except for set-ID or capability binaries, which are forbidden above). Death chain: the bot dies → the worker gets `SIGKILL` → the helper gets `SIGKILL`. L2 is the immediate containment mechanism with or without a container, and must pass the bot-kill test on its own (for killable processes; `D`-state limitation in §11.2). Cost: one extra short interpreter start per helper call, to be measured in Phase 3. If the cost is unacceptable, an alternative with the same guarantee must be designed and approved; L2 may not simply be dropped.

**Layer L3: container PID namespace (production).** In production the bot is the only direct child of the container's init (`init: true`), in a private PID namespace (`pid: host` is forbidden). When the bot exits, the init exits, the container stops, and the kernel sends `SIGKILL` to every remaining process in the namespace. For killable processes this holds even if L1 and L2 failed. L3 is an immediate containment mechanism. A survivor after the bot's death in production is a containment failure (for example a misconfigured PID namespace).

**Layer L4: supervisor post-mortem verification and startup recovery sweep.** L4 is **not** an immediate containment mechanism for the bot-death case: when the bot is dead, nothing in L4 runs. Its two parts have different roles:
- *Post-mortem (bot alive, part of the termination sequence):* after any worker exit (crash, kill or `STOP`), the supervisor sends `SIGKILL` to the worker's PGID again and scans `/proc/*/stat` for processes still in that group. The replacement worker starts only when the group is empty.
- *Startup recovery sweep (next start-up, after an earlier failure):* at bot start-up, before new workers start, the sweeper reads every `tmp/workers/*/pgid` record. Processes found in a recorded group are killed only if their start time and executable match the record's expectations, which guards against the PGID having been reused by an unrelated process. Then the records are deleted. This is **recovery of stale processes and records** after a failure that has already happened. It is never counted as satisfying the bot-death containment requirement: if a compliant worker or helper survives the bot's death, that is reported as an L2/L3 containment failure, even if a later startup sweep removes it.

**What is and is not guaranteed**

Scope: the rows below apply under the **supported Linux process model**:
- Linux;
- workers spawned and helpers launched exactly as described in §11.2–11.3;
- only allow-listed, compliant helpers;
- in production, a container with `init: true` and a private PID namespace.

"Killed" means that an ordinary, killable process (not in `D` state) is terminated by `SIGKILL` within the termination bound defined in ACCEPTANCE_CRITERIA. This is a mandatory requirement verified by tests, not best effort.

| Situation | Worker | Helper | Mechanism |
|---|---|---|---|
| Timeout, RSS cap breach, recycling, shutdown (bot alive) | Killed | Killed | L1: `SIGTERM`→`SIGKILL` of the whole process group. L4 post-mortem confirms the group is empty before cleanup and replacement. |
| Worker crashes (bot alive) | Dead | Killed | Immediate: L2 (the helper's chained parent-death signal). Then L1 group `SIGKILL` by the supervisor post-mortem, which confirms the group is empty (L4 post-mortem). |
| Bot process killed, production container | Killed | Killed | Immediate containment: L3 (PID-namespace teardown) and L2. A survivor is a containment failure. |
| Bot process killed, no container (development) | Killed | Killed | Immediate containment: L2 only (chained parent-death signal). A survivor is a containment failure. The L4 startup sweep at the next start-up is recovery only and does **not** satisfy this row. |
| Parent dies before the parent-death signal is installed | Exits immediately | Exits immediately | Race-safe check (§11.2, L2 step 3) |
| Helper that forks its own children which leave the group, or a set-ID helper | **Not guaranteed** | **Not guaranteed** | Outside the supported model. Prevented by the allow-list rules. L3 still applies in production. |
| Process in uninterruptible kernel `D` state | **Not immediately**: `SIGKILL` is delivered but takes effect only when the kernel I/O completes | Same | Explicit residual limitation (R-26). Excluded from immediate-termination guarantees and tests. The supervisor keeps the slot and job dir until exit is confirmed (§11.2). |
| Non-Linux development host | Not guaranteed | Not guaranteed | `PR_SET_PDEATHSIG` is Linux-only. Only Linux is supported for running workers. |

All of these behaviours must be tested on Linux (ACCEPTANCE_CRITERIA Phase 2, 3, 7 and 8). The guarantees above are design claims until those tests pass. A failed L2 or L3 containment test is recorded as a failure. It is not turned into a pass by later startup-sweep recovery.

### 11.4 Other limits

- Bounded `asyncio.Queue` of jobs, a per-user lock, and dispatch only to `READY` workers.
- An error-boundary middleware maps exceptions → error code → Persian message plus a correlation ID.
- If the optional ML classifier fails to load, the worker falls back to rules and logs a warning. (Not applicable in Phase 5: no ML classifier is shipped; the fallback strategy for a future one is PHASE_5.md §3.3.)

## 12. Deployment architecture (Phase 8)

- One Compose project `image-inspector`: a `bot` service whose container also holds the supervised worker processes (simplest; adequate for one VPS). Splitting workers into a separate service with a queue is a documented future option, not v1.
- `init: true`, `mem_limit`, `cpus`, `pids_limit`, non-root user, read-only rootfs, `no-new-privileges`. Private PID namespace (never `pid: host`), with the bot as the init's only direct child, which is required for L3 in §11.3.
- Volumes: `data/` (SQLite), `tmp/` (tmpfs if RAM allows, else a disk volume), read-only `models/`.
- Long polling, so no exposed ports.
- A health check verifies that the bot loop is alive (heartbeat file) and that at least one worker is `READY`.

## 13. Current process view (P14)

```
Telegram ──► bot ──► queue ──► pass 1 / pass 2 (image processor, external HTTPS)
               │                     │
               ├── encrypted blobs ◄─┘    key holder ◄──► KMS (external; emulator in dev/test)
               ├── SQLite (ciphertext content columns, pseudonymous user keys)
               ├── deletion ledger (two copies) ──► backups (local + off-site, 6 days)
               │
Mini App (Telegram WebView) ──HTTPS──► API process (/app/ files, /api/v1/) ──► SQLite
                                         └── key holder: unwraps per-user keys; never sees epoch keys
```

- **Trust boundaries:** [THREAT_MODEL.md](THREAT_MODEL.md) §3, §10–§13.
- **One writer of the ledger:** purges and delete-all requested through the API are carried
  out by the bot (`phases/PHASE_11.md` §2).
- **Deployment:** not done; readiness in [DEPLOYMENT.md](DEPLOYMENT.md). Recovery in
  [RECOVERY.md](RECOVERY.md).

