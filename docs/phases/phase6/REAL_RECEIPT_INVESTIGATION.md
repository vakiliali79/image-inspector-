# Real-receipt failure (2026-12-09): investigation, scope analysis and proposed plan

Status: **investigation only. No bot behaviour has changed.** The only additions are this document, a measurement tool (`tools/receipt_probe/`) and its output (`receipt_probe_2026-12-09.json`). Everything in §6 is a proposal awaiting the owner's authorisation.

Baseline: branch `ccr-e53f2e54-nn9xuh` at `b8625cc` (Phase 6, implemented, awaiting acceptance). Before work began, the branch matched origin and the tree was clean.

**Evidence limits**
- The real receipt image, the Telegram update that carried it, and the test VPS logs were **not available** to this investigation.
- Statements about the real image are therefore deductions from the code and from the reported numbers, and are marked as such.
- Every measured number below comes from **synthetic** fictional receipts.

## 1. Telegram download path and the 1194×1536 vs 394×507 discrepancy

**Verified from the code**
1. The bot takes `message.photo[-1]` (`bot/handlers.py`, photo handler) and downloads that file unchanged. The Bot API documents `photo` as "available sizes of the photo"; whether the array is guaranteed to be in ascending order was not verified.
2. The worker decodes the downloaded bytes in `security/validation.decode_and_sanitize`. The only change is EXIF rotation (`ImageOps.exif_transpose`) and stripping metadata into a new RGB image. **There is no resizing, downscaling or thumbnailing anywhere before the dimensions are reported.**
3. The report's "ابعاد" (dimensions) line is `ImageMetadata.width × height`, which is the decoded pixel size after EXIF rotation. `original_width × original_height` (the file header size) is shown only when rotation changed it.
4. Later stages make reduced copies internally: OCR downscales if the long side exceeds `max_side`, and quality and classification use small working copies. These never feed back into the reported dimensions, and OCR boxes are mapped back to image coordinates.

**Conclusion**
- **The file the bot downloaded was 394×507 pixels.** The bot did not shrink it.
- Both axes differ from 1194×1536 by the same factor, 3.03 (1194/394 = 3.030; 1536/507 = 3.030). That is consistent with the conversation showing the image at about 3× its pixel size (for example on a 3× density screen), or with a larger original that never reached the bot.
- Which of these is true **cannot be determined**. The bot logs no photo-variant sizes (by design: only fixed events), and the update was not available.
- Whether a larger variant was offered in that update, and `photo[-1]` was not the largest, also cannot be determined from available data.

**Measured effect of size** (synthetic, §5): downscaling the synthetic receipt from 1194×1536 to 394×507 changed OCR similarity from 0.854 to 0.841 and did not change the classification. **Size alone does not reproduce the failure.** The probe does not show that a larger image is always more accurate.

## 2. Why the receipt was classified "Handwritten — 75/100"

**Verified from the code** (`classify/rules.py`)
- The handwriting score is the sum of three rule weights:
  - `irregular_ink_rows` (0.30): ink rows cover ≥ 60 % of the page, ink share is between 2 % and 25 %, and the page is plain.
  - `unrecognised_ink` (0.35): at least half of the ink went unrecognised, there are ≥ 3 unread regions, and the page is plain.
  - `unrecognised_ink` (0.10): at least 1 line and mean OCR confidence below 0.6.
- 0.30 + 0.35 + 0.10 = **0.75**, exactly the reported 75/100.

**Root cause**
- None of the three rules detects handwriting. They detect **ink that OCR could not read on a low-colour page**, which describes a printed receipt that OCR failed on just as well.
- At the same time the receipt rules (`invoice_keywords`, `amounts`) need words OCR has read, so they score low when OCR fails.
- Poor OCR therefore pushes printed documents towards "handwriting" with a large margin, and the decision rule ("best ≥ 0.50 and margin ≥ 0.10") reports it confidently instead of returning `unknown`.

**Evaluation gap**
- Phase 5's evaluation (PHASE_5.md §9) is synthetic only. Its handwriting samples are synthetic, and its printed samples are mostly OCR-readable.
- It has no case of "printed but badly read", which is exactly this failure.

## 3. Why quality and readability became 0

**Verified from the code** (`report/scores.py`, Phase 6, not yet accepted)

**Quality** = 100 − Σ penalties of the reported issues:
- glare critical (detected) 60 + document cropping high 30 + low resolution medium 15 = 105, clamped to **0**.
- The penalties simply add up. Related defects that share a cause (a small, poorly framed photo) are counted separately.

**Readability** = 100 − [50·(1 − mean confidence) + 30·(1 − confident share) + 20·unreadable fraction + ½ × text-related quality penalties]. With the reported numbers:

| Term | Points |
|---|---|
| 50 × (1 − 0.51) | 24.5 |
| 30 × 0.9 (9 of 10 lines not confident) | 27 |
| 20 × min(1, 18 regions / (10 + n)) | up to 20 |
| **Sum of the OCR terms** | **≈ 71.5** |
| ½ × (glare 60 + cropping 30 + resolution 15) | 52.5 |
| **Total** | **≈ 124 → 0** |

**Root causes**
- **Double counting (design flaw).** The readability score already measures the OCR outcome. It then subtracts the quality penalties that *caused* that outcome a second time. Without that term, readability would be about **28**, not 0.
- **Overlapping OCR terms.** "Lines not confident" and "unreadable fraction" both count the same unreadable lines.
- **No partial-readability floor.** A score of 0 does not reflect "most of it is hard to read, some is fine".
- The weights were never calibrated on real images (PHASE_6.md §6, item 2). This is now confirmed as a practical problem.

**Glare (Phase 4, accepted)**
- Glare is reported for bright, low-saturation areas (V ≥ 250, S ≤ 40) when the page median luminance is ≤ 242.
- Severity is raised one level if a bright area overlaps **any** OCR box, unreadable boxes included.
- On a white receipt photographed against a darker surface, the paper itself can meet these conditions.
- *Deduction, not verified on the real image:* "critical glare" may be the receipt's white paper rather than a reflection. The synthetic probe does not reproduce glare, so this needs the real image (or an approved equivalent).

**Low resolution (Phase 4)** "medium" follows directly from a short side of 394 px (thresholds 480/320). It describes the file correctly.

## 4. Why Tesseract returned mostly unreadable text

**What can be said without the image**
- Mean confidence 0.51 with 9 of 10 lines low or unreadable means Tesseract recognised characters with low confidence.
- The Phase 3 tiers then turn low-confidence words into `[ناخوانا]` (below 0.60) and `(?)` (0.60–0.85). This is the accepted "never guess" policy: the report shows less than a human can read.
- Only 10 lines were found, against the roughly 12 or more a bank receipt has. That suggests that line finding (segmentation) also struggled.

**Measured** (synthetic, §5)
- A clean synthetic receipt at the same 394×507 size reads well: 12 lines, similarity 0.84, classified `invoice_receipt`.
- The real failure therefore needs other factors that the probe does not model: real camera blur or defocus, perspective, thermal-print texture, real glare, JPEG re-compression by messengers, or a different font.
- **A newly found defect:** the synthetic receipt photographed on a darker surface at full size (`photo_on_table_full`) produced **1 line and 1 word**, while the same image at 394×507 read normally (12 lines).
  - This is a reproducible Phase 3 line-segmentation failure (or a failure in its fallback) on pages with a dark border.
  - It may be related to the real failure, which reported only 10 lines.
  - It needs a dedicated Phase 3 investigation (proposed below).
- **Digits are weak even on clean input:** only 2–4 of 7 numeric tokens (amount, masked cards, date, time, tracking and reference numbers) were read exactly in every variant. For a financial-receipt use case this is the most important accuracy gap.

## 5. Probe results (synthetic, measured 2026-12-09)

**Method**
- Tool: `tools/receipt_probe/run.py`. Output: `receipt_probe_2026-12-09.json`. A second run gave identical results apart from timings.
- Inputs: one fictional 12-line receipt (Vazirmatn font, Persian digits) rendered at 1194×1536, plus the variants listed below.
- Code under test: the real Tesseract 5.3.4 engine, the Phase 4 analysis, the Phase 5 classifier and the Phase 6 scores, all unchanged.
- "Similarity" is `difflib` ratio against the reference text (readable lines only). It is a rough measure, not a CER standard.

| Case | Size | Lines | Words | Mean conf | Low/unread. lines | Similarity | Numbers exact | Quality | Readab. | Class |
|---|---|---|---|---|---|---|---|---|---|---|
| full | 1194×1536 | 12 | 34 | 0.765 | 7 | 0.854 | 2/7 | 100 | 64 | invoice_receipt |
| small | 394×507 | 12 | 34 | 0.771 | 4 | 0.841 | 3/7 | 85 | 68 | invoice_receipt |
| full + blur | 1194×1536 | 12 | 34 | 0.792 | 5 | 0.835 | 4/7 | 100 | 74 | invoice_receipt |
| small + blur | 394×507 | 12 | 33 | 0.770 | 5 | 0.835 | 4/7 | 85 | 64 | invoice_receipt |
| photo on table, full | 1194×1536 | **1** | **1** | 0.669 | 1 | **0.009** | 0/7 | 100 | 53 | unknown |
| photo on table, small | 394×507 | 12 | 36 | 0.762 | 4 | 0.835 | 4/7 | 85 | 66 | invoice_receipt |
| small → upscaled ×3 | 1194×1536 | 12 | 33 | 0.741 | 6 | 0.789 | 2/7 | 100 | 67 | unknown |
| small → gray + autocontrast | 394×507 | 12 | 34 | 0.741 | 5 | 0.794 | 3/7 | 85 | 62 | unknown |
| small → sharpen ×2 | 394×507 | 12 | 33 | 0.789 | 6 | 0.866 | 3/7 | 85 | 64 | invoice_receipt |
| small + blur → sharpen ×2 | 394×507 | 12 | 34 | 0.751 | 5 | 0.833 | 3/7 | 85 | 64 | invoice_receipt |

**Observations** (one synthetic receipt; not a benchmark)
- **Preprocessing.** Whole-image upscaling and grayscale + autocontrast made OCR worse (similarity 0.79) and changed the class to `unknown`. Upscaling adds no information, and the engine already scales each line to a target height (up to 3×). Sharpening changed similarity by +0.02 on one image, which is not evidence of a benefit. None of these transformations is justified for adoption on this evidence.
- **Readability score is too lenient.** It gave 53 to the 1-word case. The readability formula is therefore wrong in both directions: too harsh on the real receipt and too lenient on a near-total segmentation failure. It cannot be fixed by adjusting penalties; it needs an evidence-based redesign (§6, item C).

## 6. Scope analysis and proposed plan (awaiting authorisation)

**Phase state and scope**
- Phase 6 is implemented and awaiting acceptance. Phase 7 is not authorised.
- The requested work spans accepted Phases 2–5, Phase 6, the Phase 7 scope ("real-world image test campaign", "threshold recalibration") and a new external-service integration.
- The owner's rules say accepted behaviour must not change silently and phases must not be skipped. **No code change has been made.**

| Item | Phase it belongs to | Conflict |
|---|---|---|
| A. Log photo-variant sizes (width, height, byte size: numbers only) and select the largest variant within the configured limits instead of trusting `photo[-1]` | Phase 2 (accepted) | Changes accepted behaviour and adds a log event; small |
| B. Report both the processed size and the file's own size explicitly | Phase 2/6 | Wording change |
| C. Redesign the readability score: no double counting of quality penalties or of overlapping OCR terms; report partial readability, e.g. readable share of lines and words, instead of a single harsh number | **Phase 6 (current, not accepted)** | In scope, but the owner asked for calibration against real images, which are not available |
| D. Quality score: stop counting defects with a common cause independently (for example, a cap or grouping by cause) | Phase 6 | Same as C |
| E. Classifier: handwriting must need positive evidence, not just "OCR failed"; add an explicit "uncertain" result when OCR quality is low; add a "printed but poorly read" evaluation set | Phase 5 (accepted) | Changes an accepted decision |
| F. Glare: do not count white paper as glare; only bump severity for overlap with *read* text | Phase 4 (accepted) | Changes accepted thresholds; needs real images |
| G. OCR: the segmentation failure on dark-bordered photos (`photo_on_table_full`); digit accuracy on receipts | Phase 3 (closed) | Bug fix in a closed phase |
| H. Preprocessing study and a repeatable real-receipt evaluation suite (reference text, fields, all engines) | **Phase 7** | Not authorised |
| I. Gemini as a secondary vision engine | **No phase; conflicts with a hard requirement** | See below |

**Gemini: why it needs a separate owner decision before any code**
1. It reverses a **hard requirement**: "no paid AI APIs" (README) and TD-15, "Any paid/cloud AI API — rejected — Hard requirement". It also contradicts the vision statement that images are inspected locally.
2. **Privacy of financial documents.** On the free tier, Google's terms (effective 2026-03-23, read 2026-12-09) say that Google "uses the content you submit … to provide, improve, and develop Google products", and that "human reviewers may read, annotate, and process your API input and output". Sending customer bank receipts, card numbers or names on the free tier would therefore disclose them to Google and possibly to human reviewers. The paid tier says Google does not use prompts or responses to improve products and keeps logs for a limited time for abuse detection.
3. **Terms that restrict use:**
   - "You may use only Paid Services when making API Clients available to users in the European Economic Area, Switzerland, or the United Kingdom."
   - users must be 18 or older;
   - the APIs are for "professional or business purposes".
   The owner must confirm that the bot's users and use fit these terms.
4. **Rate limits are not published per model.** The rate-limits page says they "can be viewed in Google AI Studio" and that "specified rate limits are not guaranteed". Free-tier capacity therefore cannot be stated in the docs; it must be read from the owner's AI Studio project.
5. **Financial safety is unchanged and remains non-negotiable.** A Gemini reading would be one more *proposal* source. It would never post, confirm or authorise anything.

## 7. Gemini facts verified 2026-12-09 (for the decision, not yet used in code)

**Source and reliability**
- The `ai.google.dev/gemini-api/docs/*` pages now redirect (HTTP 301) to `aistudio.google.com/docs/*`. The pages read were models, pricing, rate-limits, terms, libraries, structured-output and image-understanding.
- Some details marked "summary" were taken from truncated page text and must be re-checked before implementation.

**Current stable Flash models**
- `gemini-3.8-flash`, `gemini-3.6-flash`, `gemini-3.5-flash-lite` and `gemini-3.1-flash-lite` are marked "Stable". `gemini-3-flash-preview` is "Preview".
- `gemini-2.5-flash` is deprecated (requests route to `gemini-3.5-flash-lite`).
- `gemini-2.0-flash` and `gemini-2.0-flash-lite` are shut down.
- The models page has a contradiction about 3.8 Flash: the models page calls it "previous-generation", while the pricing page calls it "our most intelligent Flash model".

**Image input**
- The pricing page lists `gemini-3.5-flash-lite` input as "text / image / video / audio".
- Image input for the other Flash IDs is not stated on the models page and must be checked on each model's own page before one is chosen.

**Pricing** (pricing page)
- Free tier, input and output: "Free of charge" for `gemini-3.8-flash`, `gemini-3.6-flash` and `gemini-3.5-flash-lite`.
- "Used to improve our products": free tier "Yes", paid tier "No".
- Paid prices: 3.8/3.6 Flash $0.75 input and $3.75 output per 1M tokens until 2026-12-31, doubling from 2027-01-01. 3.5 Flash-Lite $0.30 input and $2.50 output.

**Images** (summary; re-check)
- Inline requests may be up to 20 MB in total.
- Image MIME types: PNG, JPEG, WebP, HEIC, HEIF.
- Token cost: 258 tokens if both dimensions are ≤ 384 px; otherwise 258 tokens per 768×768 tile.

**SDK**
- Google GenAI SDK, `pip install google-genai`, imported as `from google import genai`.
- The legacy `google-generativeai` is deprecated (since 2025-11-30) and "not actively maintained".
- Its licence and dependency footprint have **not** been checked yet. A project rule requires this before any runtime dependency is added (no GPL/AGPL runtime dependencies; TD-17-style registry).

**Structured output and errors**
- The current docs set JSON-schema output with a `response_format` parameter (examples use `client.interactions.create`).
- Only a subset of JSON Schema is enforced, so the response must still be validated locally.
- Rate-limit errors are `429 RESOURCE_EXHAUSTED`.
- No request timeout is documented, so the client must set its own.

**Suggested default if Gemini is authorised:** `gemini-3.5-flash-lite`. It is stable, the pricing page confirms image input, and it is the lowest-cost stable Flash model. It would be configurable through `GEMINI_MODEL`, and the ID would be re-verified on the day of implementation.

## 8. Proposed order (each step needs the owner's go-ahead)

1. **Phase 6 completion (in the current phase).** Items C and D: score redesign without double counting, validated on owner-supplied, non-sensitive or redacted real receipt images (at least about 10, with human reference text). Without such images the change can only be shown on synthetic data, and the docs will say so.
2. **Owner decisions** needed before anything else:
   - (a) Gemini at all? Free or paid tier? Which images may be sent? Users in EEA/UK/CH?
   - (b) May accepted Phases 2–5 behaviour change for items A, B, E, F and G?
   - (c) Authorise Phase 7, where the real-image evaluation suite and recalibration belong (item H)?
3. If Gemini is approved, a separate scoped phase:
   - optional engine behind `GEMINI_ENABLED`, `GEMINI_API_KEY`, `GEMINI_MODEL` and `GEMINI_TIMEOUT_SECONDS` (pydantic-settings, the key as a secret type, never logged);
   - strict local schema validation;
   - Tesseract kept as the baseline;
   - side-by-side output and per-field comparison; Gemini text never overwrites `text_raw` or `text_norm`;
   - full fallback to local-only processing;
   - tests for disabled, missing key, timeout, 429, malformed JSON, schema failure and disagreement;
   - synthetic or approved images only until a privacy decision is recorded.
