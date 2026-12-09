# Phase 4 — Image Quality Analysis: Plan and Implementation Notes

Status: **implemented, awaiting owner review** on branch `ccr-e53f2e54-nn9xuh`, based on the Phase 3 closure
commit `fd16238d818c4e50d20ee4b95fe0d072dc3697c2` (verified present and equal to
`origin/ccr-e53f2e54-nn9xuh`, clean tree, 2026-12-09). Nothing is merged into `main` or
deployed. Phases 5–8 are out of scope.

Contents: §0 the plan as written before implementation · §1 what was built and how it
deviates from the plan · §2 checks, rules and deferred checks · §3 result schema · §4
thresholds and their basis · §5 tests and benchmark results · §6 limitations · §7
financial safety · §8 acceptance status.

## 0. Implementation plan (written before implementation)

### 0.1 Inputs reviewed

- ROADMAP Phase 4; ARCHITECTURE §3 (pipeline stage 5), §7 (quality design); REQUIREMENTS
  §1.4 (FR-QA-01…15); ACCEPTANCE_CRITERIA Phase 4; TECHNICAL_DECISIONS TD-04 (OpenCV +
  NumPy + Pillow, proposed).
- Phase 3 interfaces: `pipeline/ocr_pipeline.run` (decode → OCR → `Result`),
  `security/validation.decode_and_sanitize` (`SanitizedImage`), `workers/protocol.Result`
  (`metadata`, `ocr`), `ocr/result.OcrResult` (boxes, tiers, `orientation_degrees`,
  `skew_degrees`, unreadable regions), `ocr/ink.py` (Otsu), `ocr/segment.py`
  (projection-profile deskew, pure Pillow), `bot/handlers._result_texts`,
  `bot/messages_fa.ocr_result`, the fail-closed logger.

### 0.2 Integration point

Inside the worker, in `pipeline/ocr_pipeline.run`, **after** OCR and before the decoded
image is closed: `quality.analyse(image, ocr, jpeg_quality)`. Reasons: the image is
already decoded, sanitised and EXIF-corrected there (no second decode, no new file);
OCR supplies orientation (Tesseract OSD), text boxes, text height and unreadable regions
that the region-aware checks need (ARCHITECTURE §7); the worker's deadline, RSS limit,
process isolation and cleanup apply unchanged. The OCR result schema (v1) is **not
changed**. The worker protocol's `Result` gains one field, `quality` (documented
protocol change; both ends ship together).

A failure inside quality analysis must not discard the OCR text: it yields a quality
result with `status: "failed"` and no checks, never a job error.

### 0.3 Dependency decision

Pure Pillow (already pinned, 13.0.0) plus the standard library, as `ocr/segment.py`
already is. Every metric below maps onto Pillow C operations (`ImageFilter`,
`ImageChops`, `ImageStat`, histograms, resizing). OpenCV and NumPy (TD-04, proposed) are
**not** added: no new licence review, no extra wheel size, no new native code in the
worker. If a later metric needs them, TD-04 is revisited with owner approval.

### 0.4 Checks (owner scope) and methods

Every check works on a grayscale working copy (longest side ≤ 1600 px, box-filter
reduction) and reports an outcome per check — `ok`, `issue`, `possible`,
`not_applicable` — with its measured metrics. Every issue has: type, severity
(`low`/`medium`/`high`/`critical`), status (`detected` = evidence clear; `possible` =
uncertain indication), confidence 0–1 (heuristic, **not calibrated**), optional regions
(boxes in the user's image frame), an explanation key and a suggestion key with Persian
texts (ASCII digits).

| Check | Method | Applicability / uncertainty rules |
|---|---|---|
| Blur | Re-blur ratio (Crété-Roffet et al., 2007): fraction of neighbour-difference energy that survives an extra box blur, horizontal and vertical; on the whole image and on OCR text regions | Not applicable without detail (blank). `detected` only when whole-image and text-region measurements agree, or when there is no text and the margin is large |
| Exposure | Luminance percentiles (p1, p50, p99), mean, clipped fractions | Under: bright end still dark. Over: dark end washed out (a white page with dark text is **not** overexposed) |
| Contrast | p99 − p1 spread and RMS deviation | Separate from exposure; both may fire |
| Resolution / detail | Exact pixel dimensions; median OCR text line height in original pixels | Text height only when OCR found text |
| Rotation | Tesseract OSD result from Phase 3 (`orientation_degrees`) | Not applicable when OCR is off or found nothing |
| Skew | Projection-profile search ±20° on the Otsu ink mask of the upright image, with peak-sharpness confidence | Not applicable when the image is not text-like (ink fraction outside 0.2–30 %) |
| Glare | Clipped (≥ 250) low-saturation blobs that are clearly brighter than the page background; grid connected components → regions; stronger when an OCR unreadable region overlaps | Not applicable when the background itself is near white (glare cannot be told apart from white paper) |
| Cropping | (a) OCR words/lines touching an image edge, stronger if the edge cuts ink or the word is low-confidence; (b) a page region visible against a darker surround that runs off one or more image sides | `possible` unless two independent signals agree |
| JPEG quality (acceptance criterion) | IJG quality estimated from the file's luminance quantisation table, read while the file is open in `decode_and_sanitize` | Only for JPEG input |

Deferred with reasons (FR-QA, priority S): motion blur (FR-QA-02), noise (08),
perspective (12), uneven illumination (14) — not in the owner's Phase 4 scope; the
cheap metrics available without OpenCV were judged too false-positive-prone on text
pages to report to users before Phase 7 calibration.

### 0.5 Other work items

- Schema `quality/result.py` (version 1, strict `from_json`), carried in `Result`.
- Thresholds in one module (`quality/thresholds.py`) with documented values;
  `QUALITY_ENABLED` setting (default true).
- Persian texts `bot/quality_fa.py`; interim reply section (Phase 6 owns final
  wording and layout).
- Log event `quality_finished` with counts only.
- Financial safety: quality and OCR results are assessments; no code path creates or
  posts transactions; a static test forbids `quality/` from importing bot, storage or
  network modules.
- Tests: deterministic synthetic fixtures (generator in `tests/support/quality_images.py`)
  for every scenario in the owner's list, false-positive controls, malformed/oversized
  input, runtime and memory; a synthetic detection benchmark (`tools/quality_bench`) for
  the ≥ 90 % acceptance criterion; real-engine tests where OCR is involved.
- Docs: this file, ARCHITECTURE §3/§7, TD-04, CONFIGURATION, README, ROADMAP.

## 1. What was built

| Part | Where |
|---|---|
| Checks and entry point `analyse(image, ocr, jpeg)` | `image_inspector/quality/analyse.py` |
| Measurements (luminance, re-blur, ink mask, skew search, components) | `quality/metrics.py` |
| JPEG quality from quantisation tables | `quality/jpeg.py`; read in `security/validation.decode_and_sanitize` (`SanitizedImage.jpeg`) |
| All thresholds | `quality/thresholds.py` |
| Result schema v1 and strict parser | `quality/result.py` |
| Worker integration (after OCR, before the image is closed; failure → `status: failed`) | `pipeline/ocr_pipeline.run` / `assess` |
| Protocol field `Result.quality`, `JobOutcome.quality` | `workers/protocol.py`, `workers/supervisor.py` |
| Setting `QUALITY_ENABLED` (default `true`) | `config.py`, `.env.example`, CONFIGURATION.md |
| Persian report section | `bot/quality_fa.py`, used by `bot/messages_fa.ocr_result` |
| Log event `quality_finished` (status, counts, highest severity, ms) | `bot/handlers.py` |
| Self-check requires a quality result with `status: ok` when enabled | `cli.py` (`self_check_quality` event) |
| Synthetic fixture generator | `tests/support/quality_images.py` |
| Synthetic benchmark | `tools/quality_bench/run.py` |

### 1.1 Deviations from the plan in §0

- **Skew ink mask:** a local-contrast mask (a pixel at least 20 grey levels darker than
  its 25×25 neighbourhood mean) instead of the global Otsu mask. With Otsu, a dark table
  around a tilted page was counted as "ink" and the skew search locked onto 0°; the
  local mask keeps only small dark marks (text). The text-like gate uses the same mask
  (0.2–25 % of pixels).
- **Blank test:** p99 − p1 on a 128 px copy (≤ 8 grey levels) instead of a sharpness
  threshold; sharpness on noisy blank frames was dominated by sensor noise.
- **Overexposure** additionally needs clipped highlights (p99 ≥ 245): a pale image
  without clipping is reported as low contrast, not overexposure.
- **Contrast** is not reported again when an exposure issue already explains the narrow
  range (metric `explained_by_exposure`), so one defect gives one issue.
- **Rotation** is `detected` only when OSD was sure at its first attempt and the text read
  after rotating is mostly legible (mean OCR confidence ≥ 0.60); otherwise `possible`.
  On a blurred page OSD can be wrong; the quality report must not then claim a rotation.
- **Page detection** additionally requires a compact page shape (page area ≥ 65 % of its
  bounding box), which stopped a colourful photo from being read as a cut-off page.
- **Text cropping without OCR words** is not attempted: edge-strip ink alone did not
  separate cut text from photo content. The pipeline always has the OCR result.
- **Explanation keys** are a closed set validated by the parser (`EXPLANATIONS`), and the
  suggestion key must equal the issue type, so a worker cannot inject other keys.

## 2. Checks and the "detected vs possible" rules

Every check reports one outcome: `ok`, `issue` (a detected problem), `possible` (only an
uncertain indication) or `not_applicable` with a reason (`blank`, `no_ocr`, `no_text`,
`orientation_unknown`, `not_text_like`, `white_background`, `not_jpeg`). "Not checked"
is therefore never shown as "no problem"; the reply lists checks that could not run.

### 2.1 Rules per check

| Issue | Detected when | Possible when | Region |
|---|---|---|---|
| `blank_image` (critical) | no structure (p99 − p1 ≤ 8 on a 128 px copy) and OCR read no text | — | — |
| `blur` | re-blur ratio ≥ 0.45 and either ≥ 0.10 above that or whole-image and text-region measurements agree | the ratio is just above 0.45 with no corroboration | — |
| `underexposed` | mean < 90 and p99 < 150 (severity by p99); also a dark blank frame | — | — |
| `overexposed` | mean > 170, p99 ≥ 245 and p1 > 135 (severity by p1) | — | — |
| `low_contrast` | p99 − p1 < 110 and no exposure issue | — | — |
| `low_resolution` | short side < 720 px (exact, confidence 1.0) | — | — |
| `small_text` | median OCR line height < 12 px in the original | — | — |
| `rotated` (low: auto-corrected) | OSD sure at first attempt and OCR mean confidence ≥ 0.60 | OSD decided on the second (90° probe) attempt or recognition was poor | — |
| `skewed` | |angle| ≥ 1.5° and the projection-profile peak stands out (≥ 0.35) | peak 0.15–0.35 | — |
| `glare` | a saturated, low-saturation area ≥ 0.2 % of the image, ≥ 30 grey levels brighter than the page, over text or on the page | brightness margin < 30 (near-white paper) or not on page/text | yes |
| `text_cut_at_edge` | OCR words touch an edge **and** ink continues into the edge, with ≥ 2 words or an uncertain word on that side | a word touches the edge but no ink is cut | yes, per side |
| `document_edge_cut` | the page runs off a side **and** text is cut on that side | the page runs off a side, no text evidence | yes, edge strips |
| `jpeg_low_quality` | IJG quality < 65 and the table is an exact IJG table | the table is not an IJG table (estimate is the nearest equivalent) | — |

Confidence values are heuristic strengths of evidence (e.g. distance beyond a threshold,
agreement of two signals). They are **not calibrated probabilities**; the reply says so.

### 2.2 Persian report

The quality section appears in the first reply message, before the extracted text, so
the user sees whether to retake the photo. Per issue (mobile layout, short lines):
icon and title («احتمال …» for `possible`), severity and confidence («قطعی نیست» for
`possible`), an explanation with measured numbers in ASCII digits, the region in words
(«بالا، راست», «لبهٔ پایین», never pixel boxes) and a suggestion. At most 6 issues are
listed in full, most severe first, then a count of the rest. Unavailable checks are
listed with their reason. Final wording and layout belong to Phase 6.

### 2.3 Deferred checks (REQUIREMENTS §1.4)

| Requirement | Status | Reason |
|---|---|---|
| FR-QA-01 blur, 03 resolution and text height, 04 underexposure, 05 overexposure, 06 contrast, 07 glare (with regions), 10 rotation, 11 skew, 13 cropped text (with regions) | implemented | — |
| FR-QA-09 JPEG artifacts | partly: quality estimate from the quantisation table | 8×8 blockiness deferred (last row) |
| FR-QA-15 estimate wording | implemented as the owner's Phase 4 rule: `possible` issues are worded as uncertain («احتمال …», «قطعی نیست»); `detected` issues state the finding with a confidence score, and the report says once that confidence is an estimate. Exact metrics (pixel size, JPEG table) are stated plainly. | — |
| FR-QA-02 motion blur | deferred | Not in the owner's Phase 4 scope. Directional metrics without FFT were unreliable on text, whose strokes are themselves directional. |
| FR-QA-08 noise | deferred | Not in scope. A noise σ estimate confuses fine print and paper texture with noise; needs real-photo calibration (Phase 7). |
| FR-QA-12 perspective | deferred | Not in scope. Needs reliable page-corner detection; the page detector here only finds a bounding box. |
| FR-QA-14 uneven illumination | deferred | Not in scope. Shadows on real photos are needed to set a threshold that does not fire on every phone photo. |
| JPEG 8×8 blockiness (ARCHITECTURE §7) | deferred | The quantisation-table estimate covers files from IJG-style encoders; blockiness is needed for re-saved/screenshot images and is not in scope. |

## 3. Result schema (version 1)

Carried in the worker protocol as `Result.quality` (JSON, ASCII). `null` when quality
analysis is disabled or OCR is off. The bot validates it strictly
(`QualityResult.from_json`); anything unexpected makes the whole message invalid.

| Field | Type | Meaning |
|---|---|---|
| `schema_version` | int | `1` |
| `status` | `ok` / `failed` | `failed`: the analysis raised; no checks or issues. The OCR result is unaffected. |
| `image_width`, `image_height` | int | the decoded, EXIF-corrected image (same frame as the OCR boxes) |
| `checks[]` | ≤ 10, fixed order | `check`, `outcome`, `reason` (only when `not_applicable`), `metrics` (≤ 16 finite numbers) |
| `issues[]` | ≤ 32, most severe first | `type`, `status` (`detected`/`possible`), `severity`, `confidence` 0–1 (heuristic), `explanation` (key), `suggestion` (key = type), `regions` (≤ 16 boxes `[x0, y0, x1, y1]`, x1/y1 exclusive, inside the image), `metrics` |
| `duration_ms` | int | analysis time |

Consistency rules enforced by the parser: unique checks in the fixed order; every issue's
check present with outcome `issue` or `possible`; explanation key belongs to the issue
type; boxes non-empty and inside the image. The maximal result is under 128 KiB.
The structure holds numbers, keys and boxes only: no pixels and no text.

## 4. Thresholds and their basis

All values are in `quality/thresholds.py`. They were set on synthetic degradations with
known parameters (§5): each lower severity bound was placed where the degradation starts
to be visible on the synthetic page, and bounds were checked against clean controls of
varied size, text size, paper tone and background. **They are not calibrated on real
photographs**; that is Phase 7. They are code constants, not settings, so that a
deployment cannot silently change what counts as a problem.

| Metric | low / medium / high / critical | Note |
|---|---|---|
| Re-blur ratio (larger worse) | 0.45 / 0.60 / 0.72 / 0.84 | text region measured at ~32 px line height, so the value does not depend on the photo's pixel size |
| p99 when underexposed (smaller worse) | 150 / 115 / 80 / 45 | only when mean < 90 |
| p1 when overexposed (larger worse) | 135 / 165 / 195 / 225 | only when mean > 170 and p99 ≥ 245 |
| p99 − p1 contrast (smaller worse) | 110 / 80 / 50 / 25 | |
| Short side, px (smaller worse) | 720 / 480 / 320 / 200 | |
| Median text line height, px (smaller worse) | 12 / 10 / 8 / 6 | |
| Skew, degrees (larger worse) | 1.5 / 3 / 7 / 15 | search ±20° in 0.5° steps, refined to 0.1° |
| Glare area, share of image (larger worse) | 0.2 % / 1 % / 4 % / 15 % | one level higher over text |
| JPEG IJG quality (smaller worse) | 65 / 50 / 30 / 15 | |

## 5. Tests and benchmark

_Pending: the synthetic benchmark run (n = 40 per check) is in progress; results follow in the next commit._

## 6. Limitations

- **Synthetic evidence only.** Every rate above comes from generated pages with Pillow's
  bundled Latin font, uniform paper and simulated defects. Real phone photos (texture,
  shadows, perspective, mixed lighting, Persian script) are not measured; false
  positives and misses there are expected until Phase 7 calibration.
- **Confidence is heuristic,** not a probability; thresholds are provisional.
- **Blur** cannot distinguish defocus from motion blur, and a deliberately soft image
  (e.g. a photo of a screen) may be reported as blurred.
- **Glare** on near-white paper (page median above 242) is not judged, and on light paper
  (median above 220) it is only `possible`: a highlight cannot be told apart from white
  paper there. Real paper photographed under room light is usually darker than 220.
- **Cropping:** a page whose edges are not visible (fills the frame, or lies on a light
  background) is not checked for missing page edges; text cut exactly between two words
  or lines is not detected; detection relies on the OCR words, so text OCR missed
  entirely cannot be reported as cut.
- **Rotation** depends on Tesseract OSD; on very blurred or sparse pages OSD can be wrong,
  which is why such cases are only `possible`.
- **Skew** is measured on text rows; tables with strong lines or very short texts may
  give a weak profile and then `possible` or not applicable.
- **JPEG quality** reports the last save's setting: an image saved at low quality and
  re-saved at high quality is not caught; screenshots and PNGs are not checked.
- **Resolution** uses pixel counts and OCR line heights, not true sharpness of detail.
- **Quality runs only with OCR enabled** (it runs in the OCR worker).
- Inherited from Phase 3: OCR can take > 10 s on some pages; the quality analysis adds
  about 0.5 s and does not change the job timeout.

## 7. Financial safety

OCR and image quality analysis are **extraction and assessment components only**. The
quality package has no I/O at all: it receives pixels and an OCR result and returns
numbers, keys and boxes. It cannot create, approve, post or modify any debit or credit
transaction, and no code path in this repository does so. A static test
(`test_quality_package_is_assessment_only`) fails if `image_inspector/quality/` imports
anything beyond Pillow, the standard library and the OCR result types, or calls
`open`/`save`/write functions. Any financial transaction must go through independent
validation and an authorised confirmation process in later phases.

Privacy is unchanged: images and OCR text are not stored; the quality result contains no
content; the `quality_finished` log event holds only the status, issue counts, the
highest severity and the duration.

## 8. Acceptance status (ACCEPTANCE_CRITERIA, Phase 4)

_Pending the benchmark results (§5)._
