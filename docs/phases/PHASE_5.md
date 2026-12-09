# Phase 5 — Image Classification: Plan and Implementation Notes

> **RETIRED (2026-12-09).** This document describes the local OCR system, which was removed
> by the DeepSeek migration ([DEEPSEEK_MIGRATION.md](DEEPSEEK_MIGRATION.md)). It is kept as
> history only; none of the code, settings or Docker stages it describes exist any more.

Status: **accepted by the owner (2026-12-09, §9).** Implementation completed at commit `b461ca4` (work-in-progress commits `052cea6`, `4b51046`, `e902550`, `49740a5`). Branch `ccr-e53f2e54-nn9xuh`, based
on the Phase 4 acceptance commit `0009522` (verified equal to
`origin/ccr-e53f2e54-nn9xuh`, clean tree, Phase 4 accepted in PHASE_4.md §9). Nothing is
merged into `main` or deployed. Phase 6 is not started; it starts only on the owner's
explicit authorisation.

Contents: §0 plan · §1 what was built · §2 rules and decision · §3 ML (CLIP-family)
evaluation and fallback strategy · §4 result schema and integration · §5 tests,
evaluation, runtime and memory · §6 limitations, false positives and negatives · §7
privacy and financial safety · §8 acceptance status · §9 owner acceptance and standing
limitations.

## 0. Plan (written before implementation)

- **Inputs reviewed:** ROADMAP Phase 5, ACCEPTANCE_CRITERIA Phase 5, REQUIREMENTS FR-CLS,
  ARCHITECTURE §8, TD-05 and TD-17, the Phase 4 owner decisions (PHASE_4.md §9), and the
  worker pipeline, protocol, supervisor and bot reply code.
- **Categories (owner's list):** document/certificate, invoice/receipt, screenshot,
  poster/advertisement, handwriting, chart/table, natural photo, other/unknown. They take
  precedence over FR-CLS-01's twelve classes, which map as: document and identity
  document → `document`; invoice and receipt → `invoice_receipt`; table and
  chart/diagram → `chart_table`; product photo and natural photo → `photo`; handwritten
  note → `handwriting`; other → `unknown`.
- **Approach:** a deterministic rule-based classifier over numeric image, layout and
  OCR-derived features (Pillow and the standard library only; owner decision 1 of
  Phase 4: no OpenCV or NumPy). An optional local CLIP-family classifier only if
  licence, CPU, RAM, disk, speed and dependency checks permit (§3).
- **Integration point:** the OCR worker, after OCR and the quality analysis, on the same
  decoded, EXIF-corrected image, before the image is closed.

## 1. What was built

| Part | File | Notes |
|---|---|---|
| Features | `image_inspector/classify/features.py` | 22 numeric features: aspect, colour/saturation, flat-colour share and palette size (screenshots), edges, local-contrast ink (`quality.metrics.ink_fraction`), ink-row variation, ruled lines and chart axes, and OCR counts: readable lines, text area, mean confidence, unreadable share and count, line-height variation, tallest line, short-line share, keyword and amount counts. No text leaves this module. |
| Lexicon | `image_inspector/classify/lexicon.py` | Persian and English keywords for invoices/receipts and documents/certificates; matching-only folding (Arabic ي/ك → ی/ک, ZWNJ and tatweel removed, lower case); whole-word matches; amounts = numbers with ≥ 3 digits. |
| Rules | `image_inspector/classify/rules.py` | A table of 28 weighted rules (`RULES`), each with a reason key; score per class = capped sum; decision with an `unknown` fallback (§2). |
| Result | `image_inspector/classify/result.py` | Versioned schema (`schema_version` 1), strict `from_json` (§4). |
| Entry point | `image_inspector/classify/classifier.py` | `classify(image, ocr=None, quality=None)`. |
| Worker | `pipeline/ocr_pipeline.py` | `categorise()` wraps `classify`; any exception → `status: failed`. Option `classification_enabled`. |
| Protocol / supervisor | `workers/protocol.py`, `workers/supervisor.py` | `Result.classification`, `JobOutcome.classification`; the RESULT key set now includes `classification`. |
| Settings | `config.py`, `.env.example`, `CONFIGURATION.md` | `CLASSIFICATION_ENABLED` (default `true`; effective only with `OCR_ENABLED`). |
| Bot | `bot/classify_fa.py`, `bot/messages_fa.py`, `bot/handlers.py` | Persian section after the quality report; log event `classification_finished`. The welcome text and the OCR-off text no longer say classification comes later. |
| Self-check | `cli.py` | Requires `status: ok` when enabled; logs `self_check_classification` (status, decided). |
| Fixtures | `tests/support/class_images.py` | Seeded synthetic generators per category; `ocr_for()` builds an OCR result from the drawn text. |
| Evaluation | `tools/class_bench/run.py` | Confusion matrix, per-class accuracy, timing and peak memory; not shipped in the image. |

**Deviation from ARCHITECTURE §8:** no `CLASSIFIER=rules|ml` setting, no `fusion.py`,
no ML module (no ML classifier is shipped, §3). The result's `mode` field is `rules`
and reserved for a future mode.

## 2. Rules and decision

Each rule adds its weight to one class when its condition holds; scores are capped at
1. The weights are **initial, hand-set values**, adjusted on synthetic images (seeds
0–1029 of the generators) and the real-engine findings of §5.3; they are not calibrated
on real photographs.

| Class | Main evidence (weight) |
|---|---|
| document | ≥ 5 OCR lines, mostly long (0.30); regular line heights on a plain page (0.20); document keywords: 1 (0.25), ≥ 2 (+0.15) |
| invoice_receipt | invoice keywords: 1 (0.30), ≥ 3 (+0.20); ≥ 3 amounts (0.20); narrow receipt shape with ≥ 4 lines (0.15); ≥ 5 lines (0.10) |
| screenshot | exact flat colours on ≥ 55 % of pixels with some text (0.40); ≥ 75 % and a small palette (0.15); phone or 16:9/16:10 shape (0.20); UI colour blocks (0.10) |
| poster | colourful (0.30); large headline ≥ 4.5 % of height (0.30); few short lines (0.15) |
| handwriting | irregular ink rows on a plain page (0.30); ink that OCR could not read: ≥ 50 % unreadable and ≥ 3 unreadable regions (0.35); low OCR confidence (0.10) |
| chart_table | ruled grid ≥ 3×3 lines with thin ink (0.55); chart axes with little text (0.35); axes with short labels (0.20); axes with coloured blocks (0.20); grid with amounts (0.10) |
| photo | rich palette, no flat areas, ≤ 2 lines (0.35); no text at all (0.25); saturated colour (0.15); no ruled lines and smooth ink rows (0.10) |

**Decision** (`rules.decide`):

1. Quality check reports `blank_image` as detected → `unknown` (`blank_image`).
2. Best score < 0.50 → `unknown` (`low_evidence`); the top two classes with ≥ 0.25 are
   listed as alternatives.
3. Best minus runner-up < 0.10 → `unknown` (`close_candidates`); both are listed.
4. Otherwise the best class, with up to two alternatives within 0.20 and ≥ 0.35
   (FR-CLS-02), and up to four reason keys.

`confidence` is the winning score: a **heuristic strength of rule evidence, not a
calibrated probability** (Phase 4 owner decision 4). The Persian reply says so every
time, and calls the type an estimate ("تخمینی").

## 3. ML (CLIP-family) evaluation and fallback strategy

### 3.1 Licence screen (primary sources, read 2026-12-09)

Model cards and licence files were read from the Hugging Face model repositories (raw
`README.md`/`LICENSE`).

| Checkpoint | Weight licence | Use restriction found | Verdict |
|---|---|---|---|
| `openai/clip-vit-base-patch32` | (OpenAI CLIP release) | Model card: "**Any** deployed use case of the model - whether commercial or not - is currently out of scope"; the training data is not intended for deployed models. | **Rejected** (this bot is a deployed use) |
| `laion/CLIP-ViT-B-32-laion2B-s34B-b79K` | MIT | Model card repeats that any deployed use case is out of scope; LAION-5B is not recommended for industrial products. | **Rejected** |
| `apple/MobileCLIP-S0` | apple-amlr | Licence: research purposes only. | **Rejected** |
| `google/siglip-base-patch16-224` (repo sha `7fd15f0689c79d79e38b1c2e2e2370a7bf2761ed`) | Apache-2.0 | None found in the card. Training data (WebLi) is not public. `model.safetensors` 812,672,320 bytes (fp32, image and text towers). | **Passes the licence screen only** |

### 3.2 Decision: not shipped in Phase 5

SigLIP-base is not adopted, for reasons other than its licence:

- **Dependencies:** it needs an ONNX export (PyTorch in a build stage), `onnxruntime` and
  NumPy at runtime. The owner prefers no NumPy unless justified; nothing in the
  architecture justifies it yet.
- **Resources not known:** the VPS CPU, RAM and disk are still unknown
  (VPS_REQUIREMENTS.md). The image tower alone is several hundred MB in fp32 and would
  be loaded in every worker; the RAM and latency were **not measured** here, because the
  checkpoint was not adopted.
- **No evidence it helps:** there is no representative real labelled set to show it
  beats the rules on these eight categories, and zero-shot accuracy on Persian
  documents is unknown.
- **Process:** ACCEPTANCE_CRITERIA requires the owner's approval before any checkpoint
  enters the image (TD-05, TD-17). `models/MANIFEST.json` is unchanged: no classifier
  model was added.

### 3.3 Fallback strategy for a future ML mode (design only; no code)

If the owner later approves a checkpoint:

1. Rules always run first and remain the guaranteed result; the ML model is loaded once
   per worker in `load()`. If loading fails (missing file, checksum mismatch, runtime
   import error, out of memory), the worker logs a fixed event and runs rules only;
   the job never fails because of ML.
2. At inference, an ML exception or timeout gives the rules result with `mode: rules`.
3. Fusion: weighted sum of rule scores and ML similarity scores; keyword evidence keeps
   priority for invoice/receipt and document; the `unknown` thresholds of §2 still
   apply to the fused scores. `mode` becomes `fused`.
4. Before shipping: `MANIFEST.json` entry with source, revision and SHA-256; measured RAM
   and latency per worker on the VPS; evaluation of rules versus fused on a real
   labelled set.

## 4. Result schema (version 1) and integration

```json
{"schema_version": 1, "status": "ok", "mode": "rules",
 "label": "invoice_receipt", "confidence": 0.95,
 "scores": {"document": 0.3, "invoice_receipt": 0.95, "...": 0.0},
 "alternatives": [], "reasons": ["invoice_keywords", "amounts"],
 "features": {"lines": 14.0, "amounts": 9.0, "...": 0.0}, "duration_ms": 82}
```

- `label` ∈ the seven classes or `unknown`; `scores` covers exactly the seven classes;
  a non-unknown label must equal its score as `confidence`; `alternatives` (≤ 2) and
  `reasons` (≤ 8, known keys) are unique; `features` only known names with finite
  numbers. A `failed` result is `unknown` with everything empty.
- Parsing rejects any other key, type or value with a fixed message that echoes no
  data; the bot turns that into a protocol error, as for OCR and quality.
- **Failure isolation:** `ocr_pipeline.categorise` catches every exception from the
  classifier and returns `status: failed`. The OCR and quality results are delivered
  unchanged; the reply says the type could not be determined and that this does not
  affect the text or the quality report. OCR failures still fail the job as before
  (nothing is classified after a failed OCR).
- **Reply order:** OCR summary, image facts, quality report, image type, extracted text.

## 5. Tests, evaluation, runtime and memory

### 5.1 Test gates

All run on 2026-12-09 at the final commit's code.

| Gate | Result |
|---|---|
| `make check` with the real engine (`II_TEST_TESSERACT_LIB`/`II_TEST_TESSDATA_DIR` set, Docker up, `II_TEST_IMAGE=image-inspector:phase5-test`): lock check, ruff, ruff format, mypy strict, pytest with coverage | **1143 passed, 1 skipped** (`test_tempfiles` root-permission test: the sandbox runs as root). Total coverage 92 %; `classify/` 100 % lines and branches; `bot/classify_fa.py` 95 % branches |
| pytest without the engine | **1119 passed, 25 skipped** (24 need the real engine, 1 the root case above) |
| Docker build, `runtime` and `test` targets | built (`image-inspector:phase5` 314 MB, `:phase5-test`) |
| Test suite inside the image (`--network none --read-only`) | **1030 passed, 2 skipped** (docker CLI not in the image; chown test needs root). A first run failed one new test that read `models/MANIFEST.json`/`uv.lock`, which are not in the image by design; the repository check moved to the host-only `test_repo_hygiene.py` and the image test now checks that no ML/NumPy/OpenCV module is importable |
| Container containment (`tests/test_container_containment.py` against `:phase5-test`) | **2 passed** |
| Self-check, runtime image, production flags (`--read-only --cap-drop ALL --network none --memory 1g --cpus 2`, fake token) | **exit 0**: `self_check_ocr`, `self_check_quality` ok, `self_check_classification` ok (`decided: false`: the small test banner is correctly `unknown`), `self_check_passed`; `startup` shows `classification_enabled: true`; the token does not appear in the output |

Note: one host run without the engine, started while Docker was being brought up and
the images rebuilt, failed the containment test because it used the default
`image-inspector:phase3-test` image; with the Phase 5 test image it passes (above).

New tests (all in the default suite):

- `tests/test_classification.py` — lexicon folding and whole-word matching, features,
  every rule's class and reason, low-evidence / blank / close-candidate → `unknown`,
  one held-out synthetic image per category pair (seeds 2001–2002), uncertain inputs
  (uniform, noise) → `unknown`, determinism, keyword-only evidence cannot decide, OCR
  failures (tall line, few unreadable regions) are not taken as handwriting, schema
  round-trips, 19 invalid-field cases, missing/extra keys, label/score consistency,
  failed-result emptiness and a 300-case fuzz.
- `tests/test_classification_pipeline.py` — classification after OCR and quality,
  disabled, without quality, classifier exceptions (MemoryError, ValueError,
  ZeroDivisionError) keep OCR and quality, quality failure still classifies, OCR
  failure classifies nothing, the image is closed afterwards, option validation,
  settings, protocol (missing key, invalid value without echo, size bound), no text
  in the result, a static import ban on `classify/`, no model file and no ML/NumPy/OpenCV
  package in `uv.lock`, 12 MP runtime, peak memory, and the real engine on four
  categories.
- `tests/test_bot_classification.py` — Persian names and reasons for every key, ASCII
  digits, disclaimer, `unknown` never shows a score, failed/disabled wording, no OCR
  text in the section, reply order, and through the bot: shown in the reply, logged
  without label, scores or text; a failed classification keeps the OCR reply.

### 5.2 Evaluation (`tools/class_bench/run.py`)

**Synthetic images only; not a measure of real-world accuracy.** 12 images per
category from the seeded generators, at seeds never used for tuning; Persian samples
are rendered with Vazirmatn (Raqm) on the development host. Host: 4 vCPU Intel Xeon
@ 2.30 GHz, Python 3.12.3.

Result file: `docs/phases/phase5/class_bench_n12_seed7000.json`
(`python -m tools.class_bench.run --n 12 --seed 7000 --lib … --tessdata … --fonts …`).

| Category (12 each) | OCR = drawn text (no engine) | OCR = real Tesseract engine |
|---|---|---|
| document | 12 correct | 6 correct, 6 `unknown` |
| invoice_receipt | 12 | 12 |
| screenshot | 12 | 11, 1 `unknown` |
| poster | 12 | **1 correct, 8 → photo**, 3 `unknown` |
| handwriting | 12 | 12 |
| chart_table | 12 | 7, 5 `unknown` |
| photo | 12 | 12 |
| other → `unknown` | 12 | 12 |
| **Total** | **96/96 (100 %), 0 wrong class** | **73/96 (76.0 %), 8 wrong class (8.3 %), 15 `unknown`** |
| Persian (Vazirmatn) invoices / certificates, real engine | — | 12/12 and 12/12 |

How to read this:

- With exact text, the rules separate the synthetic categories completely. This shows
  each rule responds to the evidence it targets; it is **not** an accuracy figure.
- With the real engine, the result depends on what OCR reads. Most misses become
  `unknown` (the intended fallback). The only wrong-class errors are **posters called
  photos**: Tesseract read none of the stylised poster text over colourful backgrounds,
  and a colourful image without text looks like a photo to the rules.
- Persian keywords work end to end through the real engine on rendered Persian text.
- The rules were not re-tuned after this run (it is held out). The earlier run (seed
  5000, before the change in §5.3) had 82/96 with the real engine, 10 wrong class.

### 5.3 What the real engine showed (first run, seed 5000, before the last fix)

The first evaluation run (seed 5000) with the real Tesseract engine classified 7 of 12
synthetic certificates as **handwriting**. On pages with a drawn border, Tesseract
returned a single, page-tall "line" with one word and missed the body text. The rules
then saw ink with no readable text and took it for handwriting. This is an OCR
segmentation weakness (Phase 3), **recorded here and not changed in this phase.** The
classifier was made robust to it:

- an OCR line taller than 20 % of the image is not counted as a text line;
- handwriting now needs at least 3 unreadable regions (real handwriting gave 13–17;
  missed printed text gave 0–1).

Such pages are now `unknown` rather than a wrong class. The figures in §5.2 come from a
fresh seed (7000), run after these changes.

### 5.4 Runtime and memory

Classification time only (OCR excluded), measured in the evaluation above, per image:

| Input size | n | median | p95 | max |
|---|---|---|---|---|
| < 1 MP | 28 | 64.9 ms | 103.6 ms | 106.1 ms |
| 1–2.5 MP | 63 | 83.5 ms | 114.0 ms | 125.8 ms |
| ≥ 2.5 MP | 5 | 61.0 ms | 61.4 ms | 61.4 ms |

For reference, OCR on the same images: median 553 ms, p95 3,332 ms, max 6,621 ms. The
classifier adds roughly 10–15 % to the OCR time and does not change the job timeout.

Peak memory (fresh process; the peak is reset just before classifying, then read from
`VmHWM`):

| Image | RSS before (interpreter, Pillow, decoded image) | Peak while classifying | Added | Time |
|---|---|---|---|---|
| 4000×3000 (12 MP) | 74 MiB | 79 MiB | **+5 MiB** | 134 ms |
| 1200×1600 | 27 MiB | 40 MiB | **+13 MiB** | 89 ms |

The features work on copies of at most 800 px (and a central crop of at most 1024 px),
so the added memory does not grow with the image. The test suite bounds 12 MP runtime
(< 2 s) and added memory (< 120 MiB). Only one path exists (rules); there is no ML path
to measure. All figures are from the development host, not the VPS.

## 6. Limitations, false positives and false negatives

- **No real-world evaluation.** All accuracy figures are synthetic: generated pages with
  Pillow's bundled Latin font, Vazirmatn Persian text, simulated noise. Real phone
  photos (perspective, shadows, mixed lighting, glossy paper, real UI screenshots,
  real posters) are **untested**. No claim of real-world accuracy is made. A
  representative labelled set is needed (Phase 7).
- **Depends on OCR.** Invoice, document and handwriting evidence comes from the OCR
  result. When OCR misses the text (bordered certificates, §5.3; stylised poster
  fonts), documents become `unknown` and colourful posters can look like **photos**
  (false positive for `photo`, seen in §5.2).
- **Expected confusions:** invoice vs document when both vocabularies appear (→ often
  `unknown`, close candidates); a photo of a printed page vs a scan (both `document`;
  not distinguished); a screenshot of a document or of a chart (flat colours win:
  `screenshot`); a photographed screen (camera noise removes flat colours: not
  `screenshot`); a ruled form without text vs a table; a poster without text vs a photo;
  printed text in an unusual font that OCR cannot read vs handwriting.
- **Handwriting** is detected as "ink OCR cannot read" plus irregular rows: neat
  handwriting that OCR partly reads may not be detected (false negative); a degraded
  print page with many unreadable regions may be called handwriting (false positive).
  Handwriting content is never read (R-03).
- **Identity documents** are merged into `document`; no identity-document check exists
  and nothing here validates any document.
- **Charts:** line charts with only thin lines rely on axes detection; pie charts and
  charts without axes are not covered (→ `unknown` or `photo`).
- **Thresholds** are provisional; scores are not probabilities.
- **Untested conditions:** real camera images of every category, Persian handwriting,
  rotated or skewed inputs beyond what OCR corrects, very small images (< 300 px),
  multi-page TIFFs beyond page 1 (only page 1 is analysed), dark-mode UI variety, and
  CPU architectures other than x86-64.

## 7. Privacy and financial safety

- **No storage:** classification runs in memory in the worker on the image already
  decoded for OCR; the image is closed when the job ends; nothing is written to disk
  or the database.
- **No content leaves the worker in the result:** only class keys, numeric scores,
  reason keys and numeric features (counts, ratios). Keywords are counted, never
  copied; OCR text, card numbers and amounts are not in the result (tested).
- **Logs:** `classification_finished` holds the status, whether a class was decided, and
  the duration. The label itself is **not logged**, because it describes what the image
  shows. No scores, features or text are logged.
- **No network, no model downloads:** `classify/` imports only Pillow, the standard
  library and project modules (static test); no model file exists.
- **Financial safety:** classification is an **advisory extraction stage only.** It
  cannot create, approve, post or modify any debit or credit transaction, and no code
  path in this repository does so. A type such as "invoice / receipt" and its score are
  not proof of anything and not authorisation; the Persian reply says the type
  approves or records nothing. Any financial posting needs independent business-rule
  validation and explicit confirmation by an authorised person (Phase 4 owner decision
  6, extended to classification).

## 8. Acceptance status (ACCEPTANCE_CRITERIA, Phase 5)

| Criterion | Status |
|---|---|
| Rule-based classifier passes its tests without any ML model or ML runtime installed | **Met**: no ML package in `uv.lock`, no model file; tested (§5.1) |
| Evaluation on a labelled set (≥ 10 images per class, synthetic or real): confusion matrix and per-class accuracy for rules mode | **Met on synthetic data only** (§5.2): 12 per class, both OCR modes, plus Persian samples. **No real-world evaluation.** |
| Low-confidence results return "other/uncertain" (tested) | **Met**: `unknown` on low evidence, close candidates or blank images (tested) |
| If the ML model fails to load, the classifier falls back to rules (tested) | **Not applicable**: no ML model is shipped; the fallback strategy for a future ML mode is designed in §3.3, not coded |
| If an ML checkpoint is proposed: licences, restrictions, redistribution and provenance verified and approved by the owner before inclusion; otherwise recorded that ML is not shipped | **Met**: four checkpoints screened from primary sources (§3.1); none shipped; recorded here and in TD-05 |
| RAM and latency added by ML mode measured (if shipped) | **Not applicable** (not shipped). Rules mode measured: §5.4 |

Owner-requested items beyond ACCEPTANCE_CRITERIA: the eight owner categories (§0),
CPU-only and no network or model downloads (§7), Persian explanations with ASCII
digits (tested), failure isolation (§4, tested), privacy and financial safety (§7,
tested), CPU time and peak memory per enabled path (§5.4), limitations and untested
conditions (§6). Still outstanding from Phase 3: the exact-text accuracy criterion
(9/12); this phase found one more OCR weakness (bordered pages, §5.3).

## 9. Owner acceptance (2026-12-09)

Phase 5 was **accepted by the owner** on the reported implementation, evaluation
results, test results and documentation, **including all limitations documented in §6**.
Acceptance closes Phase 5; it does not authorise Phase 6, a merge into `main` or a
deployment.

Standing limitations recorded with the acceptance:

1. **Evaluation is synthetic only; no real-world accuracy is claimed** (§5.2, §6).
   A representative real labelled set remains Phase 7 work.
2. **Real Tesseract OCR evaluation (seed 7000): 73/96 correct (76 %), 15 `unknown`,
   8 wrong class** (§5.2). With drawn-text OCR: 96/96; Persian samples: 24/24.
3. **Posters whose text OCR cannot read may be classified as natural photos** (all 8
   wrong-class results of §5.2).
4. **No ML model was adopted.** SigLIP-base (`google/siglip-base-patch16-224`, the only
   candidate that passed the licence screen, §3) remains a **separate future decision**
   for the owner; it needs its own measurements, `MANIFEST.json` entry and approval.
5. **Classification is advisory only** and cannot create, approve or post any financial
   transaction (§7). Its type and score are not proof or authorisation; financial
   posting needs independent business-rule validation and explicit confirmation by an
   authorised person.

These are standing constraints for later phases, alongside the Phase 4 decisions
(PHASE_4.md §9). Still outstanding from Phase 3: the exact-text criterion (9/12) and
the bordered-page OCR weakness found here (§5.3).
