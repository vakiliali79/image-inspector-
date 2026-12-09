# Phase 3 — Persian and English OCR: Implementation Notes

> **RETIRED (2026-12-09).** This document describes the local OCR system, which was removed
> by the DeepSeek migration ([DEEPSEEK_MIGRATION.md](DEEPSEEK_MIGRATION.md)). It is kept as
> history only; none of the code, settings or Docker stages it describes exist any more.

Status: implemented on branch `ccr-e53f2e54-nn9xuh`; owner decisions recorded on
2026-12-08 (§9). One accuracy criterion remains outstanding (exact text, §7). Phase 4
has **not** been started and needs the owner's explicit approval. Nothing was merged
into `main` and nothing was deployed.

All numbers in this document were measured in the development sandbox on 2026-12-08
(§6). They are not VPS measurements.

## 1. What is implemented

- A fully local, CPU-only OCR stage for Persian, English and mixed images, running
  inside the existing Phase 2 worker processes (same isolation, deadlines, RSS limit,
  crash handling and temp-file cleanup). No paid API, cloud service, network call or GPU.
- Engine: **Tesseract 5.3.4** (LSTM) with **Leptonica 1.86.0**, built from source in
  the Docker image with every image codec and all network code disabled, and called
  in-process through `ctypes` (`ocr/tesseract_capi.py`). Models: `tessdata_fast` 4.1.0
  `fas` + `eng`, and `tessdata` 4.1.0 `osd` for orientation. Selection: §3.
- Own line segmentation (`ocr/segment.py`) and one recognition per text line, because
  Tesseract's page layout analysis proved unreliable on Persian (§3.4). Tesseract's
  page layout remains as a fallback.
- A stable, versioned, strictly validated result structure (`ocr/result.py`, schema
  version 1, §4) carried from the worker to the bot in the `RESULT` message.
- Text normalisation (`ocr/normalize.py`): `text_raw` is never modified; `text_norm`
  applies documented rules only. Digits always become ASCII `0123456789`.
- An interim plain-text reply in the bot (§5.4). It is deliberately minimal: the
  report engine is Phase 6.

### Module map

| Module | Responsibility |
|---|---|
| `ocr/tesseract_capi.py` | `ctypes` binding to the Tesseract C API (only the functions used); raw RGB buffers in, words/boxes/confidences out. No temp files. |
| `ocr/engine.py` | `TesseractOcr`: orientation, scaling, line path / fallback path, per-line retries, combination of readings, digit verification, word ordering on mixed lines. |
| `ocr/segment.py` | Binarisation (Otsu), 3×3 median, deskew (±6°), recursive XY-cut into blocks/columns, line bands by row projection, diacritic-dot merge, tall-band split. |
| `ocr/ink.py` | Otsu threshold, ink mask, uncovered ink bands (text the engine did not return). |
| `ocr/layout.py` | Builds the result: tiers, unreadable regions, blocks, reading order, stats, output limits. |
| `ocr/script.py` | Script of a word/line (persian, latin, mixed, digits, other) and direction (word-count based; ties → RTL). |
| `ocr/normalize.py` | Rules N1–N5 for `text_norm`. |
| `ocr/result.py` | Result dataclasses, `to_json` / strict `from_json`. |
| `pipeline/ocr_pipeline.py` | Worker pipeline: `load(options)` before `READY`, `run()` = decode/sanitise (Phase 2) + OCR. |

## 2. Integration and guarantees preserved

- **Loading**: the worker calls `pipeline.load(options)` *before* it reports `READY`,
  so the library and models are loaded once per worker process. A load failure is a
  worker start failure (`EXIT_STARTUP_FAILED`), handled by the Phase 2 supervisor.
- **Startup precheck** (bot process): library and model files must exist and be
  readable, otherwise the bot exits with code **7** and the event `ocr_unavailable`
  (fail closed; no silent fallback to "no OCR"). `OCR_ENABLED=false` selects the Phase 2
  stub pipeline explicitly.
- **Self-check** (`--self-check`) renders `SELF CHECK 0123456789` and requires OCR to
  detect text; it logs only `self_check_ocr {lines, text_detected}`.
- **Errors**: an exception inside OCR becomes `E_OCR_FAILED` for that job (the worker
  stays up); the user sees a generic message. A result too large for one protocol
  message (`MAX_MESSAGE_BYTES` = 4 MiB) becomes `E_INTERNAL`.
- **Privacy**: OCR text never enters logs. The only new log event per job is
  `ocr_finished` with counts (lines, words, low_confidence_lines, unreadable_regions,
  orientation, text_detected, truncated, ocr_ms), declared with a schema and enforced
  by the fail-closed logger. Tests assert that neither text nor the user's raw ID
  appears in the log for OCR jobs.
- **No temp files from OCR**: pixels are passed to Tesseract as memory buffers. The
  only file is still the Phase 2 input file in the job directory, removed as before.
- **No helper executable**: Tesseract runs as a library inside the worker, so the
  helper-process criterion of ACCEPTANCE_CRITERIA Phase 3 does not apply; the Phase 2
  containment tests (bot kill, worker crash, timeout) run unchanged against workers
  that now load Tesseract, and pass (§6).
- **No runtime network**: models are baked into the image; tested with
  `docker run --network none` (§6.3).

## 3. Engine selection

### 3.1 Candidates and Persian dictionary inspection

| Candidate (exact version) | Licence | Persian letters پ چ ژ گ ک ی | Persian digits | ZWNJ | Latin |
|---|---|---|---|---|---|
| PaddleOCR 3.8.0 + paddlepaddle 3.3.1, PP-OCRv5 det + `arabic_PP-OCRv5_rec_mobile` | Apache-2.0 (code and models) | all present (747-entry dictionary) | yes | **absent** | yes |
| RapidOCR 3.10.1 + onnxruntime 1.32.0, same PP-OCRv5 models in ONNX | Apache-2.0 / MIT | all present | yes | **absent** | yes |
| `arabic_PP-OCRv4_rec_mobile` (ONNX) | Apache-2.0 | all present (161 entries) | **no** (Arabic-Indic only) | absent | yes |
| Tesseract 5 `fas` (tessdata_fast 4.1.0) | Apache-2.0 | all present (95 entries) | yes | **present** | **no** → used as `fas+eng` |
| EasyOCR | — | not benchmarked: requires PyTorch at runtime (TD-15) | | | |

The Arabic-script-for-Persian hypothesis for PP-OCR is **confirmed for letters and
digits but not for ZWNJ**: those models cannot emit ZWNJ, so Persian words such as
«می‌شود» always come out as two words or one joined word. Tesseract `fas` lacks the
Arabic comma «،» (U+060C), «ۀ», «ؤ» and the Arabic separators ٫ ٬ ٪; text with these
characters is misread (measured in §3.3).

### 3.2 Benchmark set

`tools/ocr_bench/generate.py` renders a deterministic synthetic set (61 images; fonts
Vazirmatn, Noto Naskh/Sans Arabic, DejaVu; all OFL): 10 Persian, 8 English, 6 mixed
pages, each clean and degraded (blur, noise, JPEG, low contrast, slight rotation), plus
12 output-order fixtures (pure Persian; Persian with ASCII or Persian digits; Persian
with English words; punctuation; ZWNJ; number + word). Ground truth is in logical order;
the manifest records font and file SHA-256 values. **The set is small and synthetic**
(§8): differences of under ~1 percentage point between variants are within noise.

### 3.3 Results

CER/WER after the `norm` comparison (digits → ASCII and LRM/RLM/ALM removed on both
sides, as `text_norm` does). Latency is per image on the sandbox host (§6), one
process, sequential.

| Engine / variant | Persian clean | English clean | Mixed clean | Persian degraded | English degraded | Mixed degraded | Order (12) | p50 / p95 ms | Peak RSS MiB |
|---|---|---|---|---|---|---|---|---|---|
| PaddleOCR mobile det + arabic v5 | 8.2% / 35.2% | 0.0% / 0.0% | 18.7% / 36.8% | 9.9% / 38.8% | 0.0% / 0.0% | 22.3% / 41.9% | 3 | 1156 / 1528 | 652 |
| PaddleOCR server det + arabic v5 | 8.8% / 35.2% | 0.0% / 0.0% | 16.3% / 35.5% | 24.9% / 50.9% | 2.4% / 0.0% | 27.6% / 49.0% | 3 | 5861 / 8082 | 2832 |
| RapidOCR v5 det + arabic v5 | 82.6% / 103% | 0.3% / 1.0% | 69.2% / 85.2% | 80.6% / 100% | 6.1% / 1.9% | 67.2% / 85.2% | 0 | 2204 / 2910 | 544 |
| RapidOCR, same, with own post-processing | 11.4% / 42.5% | 3.4% / 4.3% | 21.0% / 47.1% | 10.5% / 39.6% | 35.6% / 40.2% | 25.8% / 44.5% | 2 | 2120 / 2962 | 542 |
| Tesseract 5.3.4 `tessdata_best` fas+eng, page layout | 8.2% / 10.3% | 0.0% / 0.0% | 3.6% / 5.2% | 4.3% / 7.0% | 0.3% / 1.0% | 9.5% / 15.5% | 9 | 502 / 822 | 66 |
| Tesseract 5.3.4 fast, page layout (= fallback path) | 6.8% / 8.8% | 0.0% / 0.0% | 4.2% / 7.7% | 6.8% / 11.4% | 0.0% / 0.0% | 6.7% / 11.0% | 9 | 294 / 422 | 94 |
| **Phase 3 product (line path, final)** | **1.5% / 4.4%** | **0.1% / 0.5%** | **2.7% / 7.1%** | **2.6% / 4.8%** | **0.1% / 0.5%** | **2.6% / 5.2%** | **9** | **559 / 779** | **91** |

Cells are CER / WER. Without the `norm` comparison (code point by code point, `raw`)
the product line reads 1.8% / 4.8%, 0.1% / 0.5%, 7.8% / 23.2%, 2.9% / 5.1%, 0.1% / 0.5%,
7.2% / 20.0%: the difference on mixed text is Persian digits in the ground truth
against ASCII digits that Tesseract `eng` returns, which `text_norm` makes equal.

PP-OCR rows: the reading order of the detected boxes is not logical order for Persian
(3/12 or worse), and WER is high because ZWNJ cannot be produced. RapidOCR without
extra post-processing returns Persian lines in visual (reversed) order. Fixing either
would need a visual-to-logical conversion (rule N0), which ARCHITECTURE §6.3 allows only
as a last resort; Tesseract returns logical order natively.

**Output order**: on all 12 order fixtures the product's word order equals the ground
truth. 9/12 match exactly after normalisation; the other 3 differ by a recognised
character, not by order: «،» read as «.» or «»» (twice; the character is not in the
`fas` model), and Latin «B» read as «8» inside a Persian line.

**Targets** (ACCEPTANCE_CRITERIA Phase 3): Persian clean CER ≤ 5% → **1.5%** (met);
English clean CER ≤ 3% → **0.1%** (met).

**Orientation**: 96/96 correct on clean pages × rotations 0/90/180/270.

### 3.4 Why Tesseract 5.3.4 and why own line segmentation

- Tesseract 5.5.0 and 5.5.4 drop whole Persian lines in page layout analysis on this
  set; 5.3.4 does not, so 5.3.4 is pinned (`docker/build_tesseract.sh`).
- Even on 5.3.4, page layout (PSM 3/4/6) fragments, merges or drops Persian lines
  depending on scale. This was reproduced with the stock Ubuntu `tesseract` CLI, so it
  is not caused by the binding. The product therefore segments lines itself and
  recognises each line with PSM 7 (single line) at a scale normalising the line height
  to 48 px (`OCR_TARGET_LINE_HEIGHT`). This reduced clean Persian CER from 6.8% to 1.5%.
- `tessdata_fast` was chosen over `tessdata_best`: with page layout, `best` was not more
  accurate on this set (Persian clean 8.2% vs 6.8%, mixed degraded 9.5% vs 6.7%) and is
  much larger (fas 3.3 MB vs 0.43 MB; eng 15.4 MB vs 4.1 MB). `best` was not measured
  with the line path.
- Not chosen: the apt `tesseract-ocr` package and the `tesserocr` wheel, because their
  `libtiff` links GPL-2+ JBIG-KIT (`libjbig`), and NFR-LIC-02 forbids GPL runtime
  dependencies. The own build has no image codecs at all.

### 3.5 Per-line recognition details (engine.py)

- **Retries**: if a line has suspicious words (below the confident tier, or implausibly
  wide per character, or the reading covers too little of the line's ink), it is read
  again at ×0.8 and ×1.2 scale and the best reading wins (an empty reading always
  loses). Retries share an 8 s budget per image.
- **Second reading with `fas` only** on Persian-dominant lines: a Latin word in the
  `fas+eng` reading is replaced by the Arabic-script word at the same place when that
  reading is at least as confident (fixes Persian words misread as English, e.g. «رمز»
  → "joy"); other words are replaced only below 0.80 confidence with a +0.05 margin.
  English lines are never touched (that corrupted "A7X" in testing).
- **Digit verification**: every word containing a digit must agree with an independent
  reading (×0.85 scale, or a retry reading). If not, the word is marked
  `disputed: true` and its tier is capped at `low`, so it is never shown as fact.
  (Measured case: «۱۵» read confidently as «۵».)
- **Word order on mixed lines** (`bidi_order`): if the Arabic-script words of a mixed
  line are not in right-to-left position order, the line's words are re-sequenced from
  their boxes by word-level bidi rules. Characters inside words are never reordered and
  no string is reversed. Otherwise the engine's order is kept.
- **Missed text**: ink bands inside a line that no word covers are reported as
  `unreadable` regions with reason `not_recognised` (`OCR_CHECK_MISSED_TEXT`).
- **Fallback**: when segmentation yields no usable lines (blank page, noise with ink
  fraction > 30%, unusual layout), Tesseract's page layout (PSM 3) is used with
  anomaly checks and rescaled retries; the result says `layout: "engine"`.

## 4. OCR result structure — schema version 1

Defined in `ocr/result.py`; serialised with `to_json()`, validated with
`OcrResult.from_json()` (unknown keys, wrong types, out-of-range values, control
characters and oversize text are rejected). Later phases consume this structure.

Coordinates: integer pixels `[x0, y0, x1, y1]` (x1/y1 exclusive) in the frame of the
decoded, EXIF-corrected image as the user sees it, before OCR rotation and scaling.

| Field | Type | Meaning |
|---|---|---|
| `schema_version` | int | `1` |
| `engine`, `engine_version`, `languages` | str | `"tesseract"`, `"5.3.4"`, `"fas+eng\|fas"` |
| `image_width`, `image_height` | int | size of the image in the user's frame |
| `orientation_degrees` | 0/90/180/270 | counter-clockwise rotation applied before recognition |
| `orientation_source` | `osd` / `osd_rotated` / `none` / `disabled` | how it was decided |
| `scale` | float | median resize factor applied before recognition |
| `skew_degrees` | float (±45) | deskew rotation applied (0 if none) |
| `layout` | `lines` / `engine` | own segmentation (primary) or Tesseract page layout (fallback) |
| `text_detected` | bool | false → "no text detected" (not an error) |
| `dominant_direction` | `rtl` / `ltr` | page direction by word count |
| `truncated` | bool | output limits reached (400 lines, 150 words/line, 20 000 chars, 400 unreadable regions) |
| `lines[]` | list | in reading order |
| `lines[].index`, `.block` | int | position in reading order; index into `blocks` |
| `lines[].text_raw` | str | engine words, unmodified, joined by one space |
| `lines[].text_norm` | str | `text_raw` after rules N1–N5 (§4.1) |
| `lines[].applied_rules` | list[str] | rules that changed this line |
| `lines[].confidence` | 0–1 | character-weighted mean of word confidences (**not accuracy**) |
| `lines[].min_confidence` | 0–1 | lowest word confidence |
| `lines[].tier` | `confident` / `low` / `unreadable` | from `confidence` (thresholds §4.2) |
| `lines[].script` | `persian` / `latin` / `mixed` / `digits` / `other` / `none` | |
| `lines[].direction` | `rtl` / `ltr` | |
| `lines[].box` | box | |
| `lines[].words[]` | list | `text_raw`, `text_norm`, `confidence`, `tier`, `box`, `disputed` |
| `blocks[]` | list | `index`, `direction`, `box`, `lines` (line indices in reading order); right-to-left column order on an RTL page |
| `unreadable[]` | list | `box`, `confidence`, `reason`: `low_confidence` (unreadable line), `empty_recognition` (line found, nothing recognised), `not_recognised` (ink no word covers) |
| `stats` | object | `line_count`, `word_count`, `mean_confidence`, `min_confidence`, `low_confidence_lines`, `unreadable_lines`, `unreadable_regions` |
| `duration_ms` | int | OCR time in the worker |

Invariants enforced by `from_json`: a `disputed` word is never `confident`; boxes lie
inside the image; block/line references are consistent; text has no control
characters.

### 4.1 Normalisation (`text_norm`)

Every rule applies to `text_norm` only, maps single code points (nothing is moved,
inserted or reordered) and never touches `text_raw`. Rules run in the order N1, N2,
N3, N4, N5; `applied_rules` lists the rules that changed the line.

| Rule | Exact mapping | Default | Owner decision (2026-12-08) |
|---|---|---|---|
| N0 | visual-to-logical conversion | **does not exist** (Tesseract returns logical order) | — |
| N1 | Persian U+06F0–U+06F9 and Arabic-Indic U+0660–U+0669 → ASCII `0`–`9` | mandatory | — |
| N2 | `٫` U+066B (Arabic decimal separator) → `.`; `٬` U+066C (Arabic thousands separator) → `,` | on (`OCR_NORM_SEPARATORS`) | **approved, on** |
| N3 | `٪` U+066A (Arabic percent sign) → `%` | on (`OCR_NORM_PERCENT`) | **approved, on** |
| N4 | `ي` U+064A → `ی` U+06CC; `ك` U+0643 → `ک` U+06A9 | **off** (`OCR_NORM_YEH_KAF`) | **stays off**: genuine Arabic text must not be silently converted to Persian letters |
| N5 | remove LRM U+200E, RLM U+200F, ALM U+061C | on (`OCR_NORM_STRIP_MARKS`) | **approved, on**, on the guarantee that `text_raw` is never modified |

Examples (from the implementation): `۳٫۵` → `3.5` (N1, N2); `۱٬۲۵۰٬۰۰۰` → `1,250,000`
(N1, N2); `۲۵٪` → `25%` (N1, N3); `علي كتاب` unchanged by default (`علی کتاب` only with
N4 on); `سلام، دنیا` unchanged (the Arabic comma U+060C is not an N2 character).

Effect on today's output: the `fas` model cannot emit `٫ ٬ ٪` (§3.1), so **N2 and N3
never fire with the shipped models** and the benchmark contains none of these
characters; they are tested on strings and results only. N4 would have changed two
Arabic `ي` in the benchmark output (degraded Persian CER 2.6% → 2.4%), but stays off.
N5 fires often: the benchmark output contained 50 LRM and 50 RLM.

ZWNJ, ZWJ, harakat, tatweel and every other code point are preserved. No dictionary,
spell-check or language-model correction exists anywhere. N5 is new relative to the
Phase 0 rule list (ARCHITECTURE §6.4 listed N0–N4).

Tests: `tests/test_ocr_text.py` (rule functions) and `tests/test_ocr_decisions.py`
(through result assembly: N2/N3 mappings on by default and switchable; N4 off by default
with Arabic text kept; N5 changes `text_norm` and leaves `text_raw` and the words'
`text_raw` byte-identical, also after the JSON round trip; defaults identical in
`Settings`, the pipeline options and `NormalizationConfig`).

### 4.2 Confidence tiers

**Approved provisionally (2026-12-08) for continued development.**

> **Tesseract confidence is not a calibrated probability and not verified accuracy.**
> A word at 0.90 is not "90% likely to be correct". The thresholds were chosen by
> inspecting benchmark output, not by a calibration study; §6.5 shows how often words in
> each tier were right on the small synthetic set, as a description only.

How confidence is calculated:
- **Word**: Tesseract's word confidence (0–100, its internal certainty) divided by 100,
  clamped to [0, 1] and **rounded to 4 decimals**. If the word came from the second
  (`fas`) reading, it is that reading's value.
- **Line**: the mean of its words' confidences weighted by word length in code points,
  rounded to 4 decimals. `min_confidence` is the lowest word value.
- **Page** (`stats.mean_confidence`): the mean of line confidences weighted by line length.

Tier mapping (applied to the rounded value; thresholds `OCR_CONFIDENT_THRESHOLD`,
`OCR_UNREADABLE_THRESHOLD`):

| Confidence `c` | Tier | Shown to the user |
|---|---|---|
| `c ≥ 0.85` | `confident` | the text |
| `0.60 ≤ c < 0.85` | `low` | the text followed by «(?)» |
| `c < 0.60` | `unreadable` | «[ناخوانا]»; also an `unreadable` region |

Boundary behaviour: exactly 0.85 is `confident`, exactly 0.60 is `low` (both "≥");
0.849996 rounds to 0.85 and is `confident`; 0.849949 rounds to 0.8499 and is `low`. A
line below 0.60 is shown as one «[ناخوانا]». The configuration is rejected unless the
unreadable threshold is lower than the confident threshold.

Further rules:
- Word and line tiers are independent: a line can be `confident` while containing a
  `low` word (e.g. 0.9 × 4 characters and 0.75 × 2 → line 0.85). The display marks each
  word by its own tier, so that word still carries «(?)».
- **Disputed digits**: a word whose digits disagree between two readings has tier at
  most `low`, and so has its line (added at Phase 3 closure, so that a line-level
  consumer cannot present a disputed number as certain). `from_json` rejects either
  being `confident`.
- The confident threshold also drives retries: a word below it makes its line
  "suspicious" and triggers re-reading at other scales.

Tests (`tests/test_ocr_decisions.py`): exact boundaries 1.0 / 0.85 / 0.8499 / 0.60 /
0.5999 / 0.0 for words and lines; rounding at both thresholds; the weighted line mean
exactly at 0.85; unreadable-region reporting at 0.5999 vs 0.60; a property test that a
disputed word and its line are never `confident` for any confidence; `mark_disputed`
behaviour; the bot marking a disputed number «(?)».

## 5. Configuration and user-visible behaviour

### 5.1 Settings (`docs/CONFIGURATION.md`)

`OCR_ENABLED` (true), `OCR_TESSERACT_LIB` (`/opt/tesseract/lib/libtesseract.so.5`),
`OCR_TESSDATA_DIR` (`/opt/tesseract/tessdata`), `OCR_MAX_SIDE` (2560),
`OCR_TARGET_LINE_HEIGHT` (48), `OCR_ORIENTATION`, `OCR_COMBINE`,
`OCR_CHECK_MISSED_TEXT`, the two thresholds, and the N2/N3/N4/N5 switches. Options
reach the worker through `SupervisorConfig.pipeline_options` and are validated strictly
(unknown keys or wrong types fail the worker start).

### 5.2 Docker build

- `fetch` stage: `docker/fetch_verified.py` downloads every file in
  `models/MANIFEST.json` (Tesseract and Leptonica source tarballs from
  snapshot.debian.org, content-addressed; models and their LICENSE from the official
  GitHub repositories at tag 4.1.0) and fails the build on any size or SHA-256
  mismatch.
- `tesseract` stage: compiler and CMake from Debian over HTTPS; minimal build; only the
  two stripped shared libraries are copied out.
- `runtime`: adds `/opt/tesseract/lib`, `/opt/tesseract/tessdata` and the licence texts
  in `/opt/tesseract/licenses` (root-owned, read-only). Image size 314 MB (Phase 2: 282 MB).
- Optional build secret `build_ca` is now also used for the fetch and apt steps.

### 5.3 Model registry

`models/MANIFEST.json` holds, per model: exact name, version (tag), URL, size,
SHA-256, code licence, weight licence, usage restrictions, redistribution terms,
conversion provenance, character set and verification date (TD-17).

### 5.4 Interim bot reply (not the Phase 6 report)

Image facts, a one-line OCR summary and the `text_norm` lines. Low-confidence words
carry «(?)»; unreadable words and lines are shown as «[ناخوانا]» ("unreadable"),
never as guessed text. Bidi embedding/override/isolate controls are stripped from the
displayed text. Long output is split at 3800 characters: the first part edits the
status message, the rest are replies. With OCR disabled the reply says text extraction
is disabled.

## 6. Results actually obtained (2026-12-08)

Host: Intel Xeon @ 2.30 GHz, 4 vCPU, 16 GB RAM, Ubuntu 24.04 (development sandbox,
running as root). Docker 29.9.3.

### 6.1 Quality gate (host)

| Check | Result |
|---|---|
| `ruff format --check`, `ruff check`, `mypy --strict` | clean |
| `make check` (lock-check, lint, format, mypy, pytest) without the OCR engine (Phase 3 closure run) | **811 passed, 18 skipped** (17 real-engine tests; 1 because root bypasses directory permissions) |
| `pytest --cov` with the engine (`II_TEST_TESSERACT_LIB` / `II_TEST_TESSDATA_DIR` → host build of the same sources; closure run) | **828 passed, 1 skipped** (root bypasses directory permissions); line+branch coverage 89% |

New Phase 3 tests: `test_ocr_text.py` (21, normalisation and script), `test_ocr_result.py`
(36, layout, tiers, schema validation, size bounds), `test_ocr_units.py` (24, box
mapping, combination, bidi ordering, segmentation on synthetic bars, deskew, noise
guard, option validation), `test_ocr_pipeline.py` (5, pipeline with a **fake** engine),
`test_ocr_decisions.py` (25, owner decisions at closure: tier boundaries, N2–N5 at result
level, disputed digits; mocked engine output),
`test_ocr_engine_real.py` (17, **real** engine and models on checksum-verified fixtures
in `tests/fixtures/ocr`), plus OCR cases in `test_protocol.py`, `test_supervisor.py`
and `test_bot.py`. Mocked tests use `tests/support/ocr.make_result` (hand-made engine
words, no engine). Real-engine tests carry the `requires_ocr_engine` marker and are
skipped, visibly, when the engine is not installed.

Real-engine test coverage: English exact match; Persian with ZWNJ and digits (CER ≤ 5%);
numbers either correct or not confident; Persian digits normalised to ASCII; mixed
Persian/English in logical order; two columns read right column first; rotations
90/180/270 corrected; blank image → no text; noise → no invented text; unreadable small
text marked, not guessed; large image reduced and boxes mapped back; JSON round trip.

### 6.2 Docker

| Check | Result |
|---|---|
| `docker build --target runtime` | succeeded; all 6 manifest files (2 source tarballs, 3 models, 1 licence) verified; 314 MB |
| `docker build --target test` | succeeded; 471 MB |
| Test suite in the container (`--network none --read-only`, uid 10001; closure run) | **739 passed, 2 skipped** (no docker CLI inside; non-root cannot chown) |
| Of which real-engine tests + Phase 3 decision tests in the container | 17 + 25 = 42 passed |
| Host-side containment test against the Phase 3 test image | 2 passed (final run: container exit 0.14 s; worker, helper and tracker gone after 0.16 s) |
| Non-root | `uid=10001(app)` |
| Models in image | SHA-256 equal to the manifest |
| `docker compose config` | valid |

### 6.3 Self-check and network

`--self-check` with `--network none --read-only --cap-drop ALL --pids-limit 64
--memory 1g --cpus 2` and a fake, format-valid token: exit 0, `self_check_ocr
{lines: 1, text_detected: true}`, total container run 4.6 s. With
`OCR_TESSDATA_DIR` pointing to an empty directory: exit **7**, event `ocr_unavailable`.

### 6.4 Resource measurements

In the container, `--cpus 1 --memory 1g` (compose defaults), one worker, median of 3:

| Fixture | Size | Lines | OCR ms |
|---|---|---|---|
| Model load | — | — | 135 |
| English, 3 lines | 900×252 | 3 | 306 |
| Persian, 3 lines | 900×252 | 3 | 367 |
| Mixed, 2 lines | 900×188 | 2 | 280 |
| Persian digits | 900×124 | 1 | 103 |
| Two Persian columns | 1200×188 | 4 | 154 |
| Unreadable (tiny) text | 225×63 | 3 | 196 |
| Persian page upscaled to 12 MP | 6546×1833 | 3 | 481 |

Peak RSS of the process: 84 MiB for these fixtures, 149 MiB after the 12 MP image.
On the host (no CPU limit): benchmark p50/p95 559/779 ms with peak RSS 91 MiB; a dense
12 MP page ~2 s; a blank 12 MP image ~0.7 s; 2 MP random noise ~2.5 s (no text
returned); worst peak RSS observed in any test 245 MiB — far below
`WORKER_RSS_LIMIT_MB` (1536). Time grows with the number of text lines (one
recognition per line, plus retries for suspicious lines, capped by an 8 s budget).

### 6.5 Word accuracy per tier (descriptive, not calibration)

`python -m tools.ocr_bench.tier_accuracy SET_DIR --lib … --tessdata …` runs the shipped
default configuration on the benchmark set (60 images: the 61 files of §3.2 minus the
manifest; 1329 reference words). The product's words (`text_norm`, reading order) are
aligned to the ground-truth words (same normalisation) by word-level edit distance; a
word is correct only if it is aligned to an **identical** ground-truth word (ZWNJ
included). Substituted and inserted words are incorrect; so is a correctly read word
placed in the wrong position. Reference words with no output at all ("missed") have no
tier.

| Category | Images | Reference words | Missed | confident correct | low correct | unreadable correct |
|---|---|---|---|---|---|---|
| clean English | 8 | 209 | 0 | 206/206 (100.0%) | 2/3 | 0 words |
| clean mixed | 6 | 155 | 0 | 127/133 (95.5%) | 16/18 | 2/5 |
| clean Persian | 10 | 273 | 0 | 221/227 (97.4%) | 37/43 (86.0%) | 5/5 |
| degraded English | 8 | 209 | 0 | 208/209 (99.5%) | 0 words | 0 words |
| degraded mixed | 6 | 155 | 1 | 130/130 (100.0%) | 17/21 | 1/4 |
| degraded Persian | 10 | 273 | 0 | 222/226 (98.2%) | 33/40 (82.5%) | 5/7 |
| order fixtures | 12 | 55 | 0 | 47/49 | 4/5 | 1/1 |
| **all** | **60** | **1329** | **1** | **1161/1180 (98.4%)** | **109/130 (83.8%)** | **14/22 (63.6%)** |

Words containing digits: `confident` 54/58 correct, `low` 21/30, `unreadable` 0/2.
Disputed words: 0 `confident` (as guaranteed), 29 `low` (21 correct), 1 `unreadable`.
The 4 wrong `confident` digit words: «June 14» → «4» (0.96) and «B» → «8» (0.93) are
recognition errors; «742» and «100» were read correctly but placed in the wrong word
order on a mixed line (the known number-ordering ambiguity, §8).

Reading: on this set the tiers are ordered as intended (confident > low > unreadable),
and unreadable words, which are never shown as text, were still right 64% of the time,
so the 0.60 threshold hides some correct text. The samples are small (the `low` and
`unreadable` tiers have 130 and 22 words), synthetic and rendered with clean fonts.
**No statistical calibration is claimed**, and these rates must not be quoted as
probabilities for real images.

## 7. Acceptance criteria (Phase 3) — status

| Criterion | Status |
|---|---|
| Model registry with complete entries; build verifies checksums | Met for the selected models (`models/MANIFEST.json`). Rejected candidates' models were verified against their publishers' registries during benchmarking but are not in the manifest, since they are not shipped. |
| Persian capability check per candidate | Met (§3.1). |
| Benchmark report: RapidOCR, PaddleOCR, Tesseract | Met (§3.3). Engine choice approved by the owner (2026-12-08). |
| Persian clean CER ≤ 5%, English clean CER ≤ 3% | Met: 1.5% and 0.1% (small synthetic set). |
| Output order (reading order of the 12 order fixtures), no generic reversal | **Accepted by the owner (2026-12-08): 12/12.** No reversal code exists; `bidi_order` re-sequences whole words from geometry and is unit-tested. |
| Exact text of the 12 order fixtures, code point by code point (separate criterion) | **Not accepted, outstanding: 9/12.** The 3 failures are recognition errors: «،» read as «.» and as «»» (not in the `fas` model), Latin «B» read as «8». |
| `text_raw` preserved | Met (`text_raw` built only from engine words; unit tests). Note: the combination step may take a word from the second (`fas`) reading; it is still unmodified engine output. |
| Reading order, two columns | Met (real-engine test). |
| Boxes and confidences; low-confidence / unreadable regions on degraded fixtures | Met. |
| No text → "no text detected" | Met. |
| Rotation 90/180/270 corrected | Met (tests; 96/96 in the benchmark). |
| Helper executable checks | Not applicable (library, no helper process). |
| No runtime network | Met (`--network none` self-check and test suite). |

## 8. Known limitations

- **Small synthetic benchmark.** 61 rendered images; no photographs of real
  documents, screenshots or receipts. Real-world accuracy is unmeasured. Variant
  differences under ~1 point are noise.
- **Characters missing from `fas`**: «،», «ۀ», «ؤ», ٫ ٬ ٪ cannot be produced and are
  misread (e.g. «،» → «.»). N2/N3 therefore cannot trigger with this model.
- **Confident errors still happen** (§6.5): 19 of 1180 `confident` words were wrong,
  including two digit misreadings: «June 14» read as «June 4» at 0.96 (not disputed) and Latin «B» read as «8» at 0.93.
  Confidence is not accuracy.
- **Not every digit word is cross-checked**: digit verification runs only on the line
  path, and only while the per-image retry budget (8 s) lasts. On the fallback page
  layout path (`layout: "engine"`) and on lines after the budget is spent, a digit word
  is neither verified nor disputed and can be `confident`.
- **Exact text criterion outstanding** (§7): 9/12 order fixtures match exactly.
- **Numbers in mixed lines**: reconstructing word order from geometry is ambiguous for
  numbers next to Persian text ("IR 742" vs "100 Mbps"); the engine's order is kept
  unless it is evidently wrong.
- **Layout**: no table detection (FR-OCR-14, could-have, not implemented); boxes are
  axis-aligned rectangles, not quadrilaterals (FR-OCR-04 asks for quadrilaterals;
  Tesseract does not provide them); skew is corrected only within ±6°; curved or
  perspective-distorted text is not handled.
- **Handwriting** is not supported beyond what the printed-text models happen to read.
- **Latency scales with line count**; a dense page with many suspicious lines can take
  several seconds on one CPU. The per-image retry budget and the Phase 2 job deadline
  (`JOB_TIMEOUT_SECONDS`) bound it.
- **Sandbox only**: measurements are from a 4-vCPU development host, not the VPS.
- Tesseract C API through `ctypes`: a crash in native code kills the worker (handled by
  the supervisor as `E_WORKER_CRASHED`), not the bot.

## 9. Owner decisions (2026-12-08)

1. **Approved**: Tesseract 5.3.4 with Leptonica 1.86.0 and the current OCR architecture
   (own line segmentation, per-line recognition, page-layout fallback).
2. **Approved**: Tesseract pinned strictly to 5.3.4; no automatic upgrade.
3. **Approved**: N5, on the strict guarantee that `text_raw` is never modified.
4. **Approved**: N2 on by default. 5. **Approved**: N3 on by default.
6. **Decided**: N4 stays off by default; genuine Arabic text must not be silently
   converted to Persian letters.
7. **Approved provisionally** for continued development: thresholds 0.85 / 0.60, with
   the explicit statement that Tesseract confidence is not a calibrated probability or
   verified accuracy (§4.2, §6.5).
8. **Accepted**: reading order, 12/12.
9. **Not accepted, outstanding**: exact text accuracy, 9/12 — a separate criterion.

Closure work requested with these decisions (done, §4.1, §4.2, §6.5): boundary tests,
result-level N5 test, N2/N3/N4 tests, disputed-digit guarantee (including the line
tier), and the word-accuracy-per-tier report. Phase 4 needs the owner's explicit
approval.
