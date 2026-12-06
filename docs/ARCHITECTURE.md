# Image Inspector — Architecture

Status: Phase 0 proposal. Module names and the layout are proposals that Phase 1 will fix in code.

## 1. Architectural principles

1. **Local only.** All inference happens inside our containers. No runtime network calls except to the Telegram Bot API.
2. **Separate I/O from CPU work.** The async Telegram process never runs OCR or OpenCV directly. CPU work runs in a separate worker process pool.
3. **Pure core, thin adapters.** Analysis modules take a decoded image array and return typed results (dataclasses or Pydantic models). They do not know about Telegram. This makes them testable offline.
4. **Pluggable engines.** OCR and classification sit behind interfaces, so engines can be swapped or benchmarked (PaddleOCR / RapidOCR-ONNX / Tesseract; rules / CLIP-ONNX) through configuration.
5. **Explainability by construction.** Every score is computed from named metrics that are stored in the result object and shown in the report.
6. **Ephemeral data.** Images and text live only in memory and in a per-job temp directory, which is always removed.

## 2. High-level view

```
                 ┌──────────────────────────────────────────────┐
 Telegram ◄────► │  bot process (asyncio, aiogram 3)            │
 Bot API         │  ├─ routers: /start /help /settings /stats    │
 (long polling)  │  ├─ media handler → intake/validation         │
                 │  ├─ rate limiter + job queue (bounded)        │
                 │  ├─ report renderer → message/TXT sender      │
                 │  └─ storage (SQLite: settings, counters)      │
                 └───────────────┬──────────────────────────────┘
                                 │  submit(job: temp path, settings)
                                 ▼  (ProcessPoolExecutor, N workers)
                 ┌──────────────────────────────────────────────┐
                 │  analysis worker process (models preloaded)  │
                 │                                              │
                 │  load+sanitize → preprocess → orientation    │
                 │        │                                      │
                 │        ├──► quality analyzers (OpenCV/NumPy) │
                 │        ├──► OCR engine (det → cls → rec)     │
                 │        │      └─► layout & reading order     │
                 │        └──► classifier (rules [+ CLIP-ONNX]) │
                 │                     │                         │
                 │             scoring engine                    │
                 │                     ▼                         │
                 │         InspectionResult (pure data)          │
                 └──────────────────────────────────────────────┘
                                 │
                                 ▼
            report engine (Persian text, digit normalisation, bidi,
            HTML escaping, splitting, TXT attachment) → Telegram
```

Why a process pool instead of threads: PaddlePaddle, ONNX Runtime and OpenCV release the GIL only partly, and their memory is easier to bound and recycle per process. If a worker crashes (for example a segfault in a native library), the bot survives and can respawn it. Workers are recycled after N jobs (`max_tasks_per_child`) to limit memory creep.

## 3. Processing pipeline (per image)

| # | Stage | Input → Output | Notes |
|---|---|---|---|
| 0 | Pre-download check | Telegram `file_size`, MIME | Reject if the file is too big or not an image. |
| 1 | Download | → `tmp/<job_uuid>/in.bin` | Streamed to disk with a size cap. |
| 2 | Decode and sanitise | bytes → RGB `ndarray` | Pillow decode, check `MAX_IMAGE_PIXELS`, `exif_transpose`, drop metadata, first frame only, convert to RGB (alpha flattened on white). |
| 3 | Working copies | → `orig_meta`, `work_img` | Keep original dimensions for the resolution metrics. Downscale to the OCR working size. |
| 4 | Orientation | → rotated image + angle | Page orientation classifier (0/90/180/270) and a text-line orientation check. |
| 5 | Quality analysis | image → `[QualityIssue]`, `metrics{}` | Global metrics first. Region metrics (glare blobs, edge crops) after OCR boxes are known. |
| 6 | OCR | image → `[TextLine(box, text, conf, script)]` | Detection, then recognition per crop. Script detection per line (Persian/Latin/mixed/digits). |
| 7 | Layout | lines → blocks, reading order | Cluster lines into blocks. Order blocks RTL for Persian-dominant pages. Optional table grid detection. |
| 8 | Unreadable regions | det boxes + rec conf → `[Region]` | Boxes detected but recognised with very low confidence or empty text. |
| 9 | Classification | image + OCR features → `ClassResult` | Rules always run. ML classifier if enabled. The results are fused. |
| 10 | Scoring | metrics + OCR stats → scores + factor list | Pure functions, documented weights. |
| 11 | Result | → `InspectionResult` | Plain data, serialisable, contains no image. |
| 12 | Report | result + user settings → messages + optional TXT | Persian templates, ASCII digits, bidi marks, HTML escape, split at 4096 characters. |
| 13 | Cleanup | — | `shutil.rmtree(job_dir)` in `finally`, plus a periodic sweeper. |

## 4. Module responsibilities (proposed package layout)

```
image_inspector/
├── config.py            # pydantic-settings: env vars, validation, defaults
├── logging_setup.py     # JSON logs, correlation IDs, redaction filter
├── security/
│   ├── tempfiles.py     # job dir creation under fixed root, safe cleanup, sweeper
│   └── validation.py    # size, magic bytes, decode, pixel limits
├── bot/
│   ├── app.py           # Bot/Dispatcher setup, polling, graceful shutdown
│   ├── routers/         # commands.py, media.py, settings.py, stats.py
│   ├── middlewares.py   # access control, rate limit, error boundary
│   ├── queue.py         # bounded job queue, per-user single-job lock
│   └── messages_fa.py   # all Persian UI strings
├── pipeline/
│   ├── runner.py        # orchestrates stages, timings, timeout (runs in worker)
│   ├── worker.py        # process initializer: load models once
│   └── models.py        # dataclasses: TextLine, Block, QualityIssue, InspectionResult...
├── imaging/
│   ├── io.py            # decode, exif, sanitize, resize
│   └── geometry.py      # boxes, rotation, perspective helpers
├── ocr/
│   ├── base.py          # OcrEngine protocol
│   ├── paddle_engine.py # PaddleOCR / RapidOCR adapter
│   ├── tesseract_engine.py  # optional comparison/fallback engine
│   ├── script_detect.py # Persian/Latin/digit classification of strings
│   ├── bidi.py          # logical-order fixes for RTL output
│   └── layout.py        # line grouping, blocks, RTL reading order, tables
├── quality/
│   ├── blur.py  exposure.py  contrast.py  glare.py  noise.py
│   ├── compression.py  geometry.py (skew/rotation/perspective)
│   ├── cropping.py  illumination.py  resolution.py
│   └── registry.py      # runs all checks, normalises outputs to QualityIssue
├── classify/
│   ├── base.py          # Classifier protocol
│   ├── rules.py         # heuristic classifier (layout + colour + keywords)
│   ├── clip_onnx.py     # optional zero-shot classifier
│   └── fusion.py
├── scoring/
│   ├── quality_score.py
│   └── readability.py
├── report/
│   ├── digits.py        # digit normalisation (Persian/Arabic-Indic → ASCII)
│   ├── text_norm.py     # optional ي→ی, ك→ک, ZWNJ preservation
│   ├── render_fa.py     # Persian report templates
│   └── telegram_format.py  # HTML escape, split, TXT attachment builder
└── storage/
    ├── db.py            # SQLite (aiosqlite), migrations
    └── repo.py          # settings + counters; never content
tests/  (mirrors package; fixtures/ with synthetic images)
docker/ Dockerfile, compose.yaml, compose.prod.yaml
models/ (build-time populated, git-ignored, checksummed manifest committed)
docs/
```

## 5. Key data model (proposal)

```text
TextLine     : id, polygon[4], bbox, text_raw, text_norm, confidence, script(fa|en|mixed|digits), block_id, order
TextBlock    : id, bbox, line_ids, direction(rtl|ltr), kind(paragraph|table|single)
Region       : bbox, reason(low_conf|unreadable|cropped|glare), confidence
QualityIssue : code, severity(none|low|medium|high), region|None, confidence, metrics{}, suggestion_key
ClassResult  : label, confidence, alternatives[(label, conf)], source(rules|ml|fused)
Scores       : quality(0-100), readability(0-100|None), factors[(name, impact)]
InspectionResult : image_meta(w,h,format,orig_w,orig_h), orientation, issues[], lines[], blocks[],
                   regions[], classification, scores, timings{stage: ms}, engine_versions{}
```

SQLite (persistent, non-content):

```text
users(user_hash PK, created_at, settings_json, is_admin)
usage(user_hash, day, images, total_ms, errors)     -- aggregate per day
events(id, ts, user_hash, image_class, duration_ms, status, error_code)  -- optional, TTL-pruned
```

## 6. OCR and reading order design

- **Detection**: a DB-family text detector (PP-OCR det) returns line quadrilaterals. The script does not matter for detection.
- **Recognition**: run the Arabic-script recognition model (which covers Persian letters) and the English/Latin model. Strategy, decided in the Phase 3 benchmark:
  - (a) run both models on every crop and pick the result with higher confidence and a plausible script; or
  - (b) run the Arabic-script model first and re-run with the Latin model only on crops whose output is mostly Latin or low-confidence.
  Option (b) is expected to be cheaper.
- **Logical order**: some Arabic-script recognisers emit characters in visual (left-to-right) order. A test with known Persian strings decides whether reversal is needed. The fix lives in `ocr/bidi.py` and is unit-tested with mixed fa/en/digit strings.
- **Reading order**: sort lines into rows by y-overlap. Within a block, order lines top-to-bottom. Order blocks by column, right-to-left when the page is Persian-dominant (more than 50% Arabic-script characters), otherwise left-to-right.
- **Confidence tiers** (configurable): `≥ 0.85` confident, `0.60–0.85` low confidence (shown and marked), `< 0.60` or empty → unreadable region (text not shown as fact).
- **Never invent text**: no dictionary or LM autocorrection is applied. Optional character-level normalisation (Arabic Yeh/Kaf → Persian) is applied only to the normalised view, and the raw text is kept.

## 7. Quality analysis design (metric → method)

| Check | Method (OpenCV/NumPy) | Output nature |
|---|---|---|
| Blur | Variance of Laplacian plus Tenengrad, normalised by image size. Also computed on text regions when OCR boxes exist. | Estimate |
| Motion blur | FFT spectrum anisotropy / directional gradient energy ratio | Estimate, lower confidence |
| Resolution | Pixel dimensions, median text line height in px (from OCR boxes) | Exact (dimensions) / estimate (text) |
| Brightness / under- / overexposure | Luminance mean, percentiles, clipped-pixel fractions (≤ 2 / ≥ 253) | Measured, then thresholded |
| Contrast | RMS contrast, p95–p5 spread, local contrast in text regions | Measured |
| Glare | Bright, low-saturation connected components in HSV, filtered by area. Gives regions. | Estimate with regions |
| Noise | Robust noise σ (median absolute deviation of a Laplacian/high-pass) | Estimate |
| JPEG artifacts | 8×8 blockiness metric plus JPEG quantisation table quality estimate when available | Estimate |
| Rotation | Orientation classifier / text line orientation | Model confidence |
| Skew | Dominant angle of OCR line boxes (median), Hough lines fallback | Measured angle |
| Perspective | Largest quadrilateral contour (page) corner angles / line convergence | Estimate |
| Cropped text | OCR boxes within k px of an image edge, and partial page contour touching edges | Estimate with regions |
| Uneven illumination | Large-kernel background estimate (morphological / Gaussian), variance across tiles | Estimate |

Thresholds live in a single YAML/py config with references. They are calibrated in Phase 7 on the test set.

## 8. Classification design

- **Rules (always on)**: features are text area ratio, line count, line regularity, column structure, aspect ratio, colourfulness, edge density, a UI-like flat-colour ratio (screenshots), ruled-line grid detection (tables), and keyword lexicons in Persian and English (for example `فاکتور`, `جمع کل`, `رسید`, `invoice`, `total`, `کارت ملی`, `شماره ملی`). A transparent score table produces label confidences.
- **ML (optional, config `CLASSIFIER=ml|rules`)**: CLIP ViT-B/32 image encoder exported to ONNX, possibly INT8-quantised, with precomputed text-prompt embeddings for each class. The text embeddings are computed at build time, so the text encoder is not needed at runtime. Zero-shot, no training required.
- **Fusion**: weighted combination. Keyword evidence may override the ML label for document subtypes (invoice/receipt/ID), because CLIP is weak at those.
- Confidence below the threshold → `other / uncertain`.

## 9. Scoring design

- **Quality score** = 100 − Σ (weight_i × penalty_i), where each penalty_i ∈ [0, 1] comes from a calibrated piecewise-linear mapping of metric i. The result is clamped to 0-100. The top 3 penalties are listed as factors.
- **Readability score** (only if text is detected) = a weighted blend of: mean OCR confidence (length-weighted), the fraction of lines above the confidence threshold, the text-height adequacy, the blur and contrast sub-scores inside text regions, and a penalty for the unreadable-area fraction and cropped-text.
- Both are labelled "تخمینی" (estimate). The report states that OCR confidence ≠ accuracy.

## 10. Report engine and digits

- `digits.normalize_digits(s)` uses `str.translate` with a 20-entry table (Persian ۰–۹ and Arabic-Indic ٠–٩ → 0–9). It is idempotent and leaves every other code point unchanged (property-tested).
- All numbers are formatted through a single `fmt_num()` helper (ASCII digits, `,` thousands separator optional, `%` sign), so Persian digits cannot reach the output through locale formatting.
- Bidi: wrap number+unit fragments with LRM/RLM where needed, and use RLM at the start of RTL lines that begin with Latin/digits.
- Telegram HTML mode: escape `<`, `>`, `&` in all dynamic text. OCR text goes inside `<pre>` or plain text when it is short. Long text goes into a `.txt` attachment with a UTF-8 BOM-free encoding and a short header.

## 11. Concurrency, limits and failure handling

- Bounded `asyncio.Queue` of jobs, a per-user lock, a global semaphore = number of workers.
- `loop.run_in_executor(process_pool, run_pipeline, job)` with `asyncio.wait_for(timeout)`. On timeout the worker is killed and replaced, the temp dir is removed, and the user is notified.
- An error boundary middleware maps exceptions → error code → Persian message plus a correlation ID.
- If the ML classifier fails to load, the bot falls back to rules automatically and logs a warning.

## 12. Deployment architecture (Phase 8)

- One Compose project `image-inspector`: a `bot` service, where the process pool lives inside the same container (simplest; adequate for one VPS). Splitting into a separate `worker` service with a Redis queue is a documented future option, not v1.
- Volumes: `data/` (SQLite), `tmp/` (tmpfs if RAM allows, else a disk volume), read-only `models/`.
- Long polling, so no exposed ports. Memory/CPU limits are set in Compose (`mem_limit`, `cpus`) to protect other VPS services.
- A health check verifies that the bot loop is alive (a heartbeat file updated by the bot) and that workers have loaded.
