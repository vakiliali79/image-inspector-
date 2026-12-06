# Image Inspector — Risk Register

Status: Phase 0 (revision 1).
Scales: Likelihood (L) and Impact (I) are rated 1-5. Score = L × I. Owner is "dev" (development) or "PO" (product owner) unless stated.

| ID | Risk | L | I | Score | Mitigation | Phase |
|---|---|---|---|---|---|---|
| R-01 | **Persian OCR accuracy is lower than expected** with free CPU models, especially on photos (vs scans), small fonts and stylised poster fonts. | 4 | 5 | 20 | Benchmark RapidOCR/ONNX, PaddleOCR and Tesseract on a labelled Persian set before choosing (TD-03). Consider a two-engine mode if the measurements justify it. Preprocessing (deskew, contrast/CLAHE, upscaling small text). Honest confidence marking. Set user expectations in `/help`. | 3, 7 |
| R-02 | **Text-order errors**: an engine emits Arabic-script text in a non-logical order, or mixed fa/en/digit lines come out jumbled. A naive "reverse the string" fix would corrupt numbers and Latin words. | 4 | 4 | 16 | Never reverse generically (TD-16). Code-point-level output-order fixtures per engine. Engines that fail are not selected unless a verified, owner-approved conversion (rule N0) passes all fixtures. Geometric segment ordering only. | 3 |
| R-03 | **Handwritten Persian** is essentially unsupported by free CPU models. | 5 | 3 | 15 | Declare it best effort. Classify handwriting and report low confidence. Never present it as verified. PO to accept (open question 6). | 3, 5 |
| R-04 | **Unknown VPS resources**: too little RAM or CPU, no AVX, or an ARM CPU without compatible wheels. | 3 | 5 | 15 | Tiered configuration (`VPS_REQUIREMENTS.md`). Verify wheels in Phase 1 before writing OCR code. PO to provide specs. | 0, 1 |
| R-05 | **Telegram reachability**: if the VPS is in a network where Telegram is filtered, the bot cannot reach `api.telegram.org`. | ? | 5 | — | Ask the PO (open question 2). Options: a VPS outside the filtered network, or a configured outbound proxy (a proxy library would need licence verification). | 0, 8 |
| R-06 | **Model/package hosts blocked or unstable** from the VPS. | 3 | 3 | 9 | Build images where the network allows, then transfer them. Pin checksums. Models are baked into the image. | 1, 8 |
| R-07 | **OCR framework API churn** across major versions, and a heavy runtime. | 3 | 3 | 9 | Pin exact versions. Wrap behind the `OcrEngine` interface. Decide by benchmark. | 3 |
| R-08 | **Telegram photo compression** reduces OCR quality. | 5 | 3 | 15 | Detect compressed photos and recommend sending as a file (FR-BOT-06). The resolution check reports low text height. | 2, 4 |
| R-09 | **20 MB download limit** of the cloud Bot API. | 2 | 2 | 4 | Clear error message. A self-hosted Bot API server is an optional later step. | 2 |
| R-10 | **CPU contention and latency** under concurrent use, starving other VPS services. | 3 | 4 | 12 | Bounded queue, worker count, thread caps, Compose `cpus`/`mem_limit`/`pids_limit`, per-user rate limits, supervisor-enforced deadlines. | 2, 7, 8 |
| R-11 | **Memory growth / leaks** in native libraries over long uptime. | 3 | 3 | 9 | Supervisor recycling after N jobs or at an idle-RSS threshold, an RSS hard cap with kill, soak tests in Phase 7, container memory limit. | 2, 7 |
| R-12 | **Quality metrics misfire** (dark-themed screenshots flagged as underexposed, white pages as overexposed, bokeh as blur). | 4 | 3 | 12 | Context-aware thresholds, blur evaluated on text regions, wording as estimates, calibration in Phase 7. | 4, 7 |
| R-13 | **Classification confusions** (invoice vs receipt vs document; poster vs advertisement). | 4 | 2 | 8 | Keyword evidence, show alternatives, "uncertain" fallback. | 5 |
| R-14 | **Privacy leakage via logs, crash dumps or temp files** (ID documents are sensitive). | 2 | 5 | 10 | Redaction filter, no content logging, supervisor-owned cleanup plus a sweeper, tmpfs, tests that scan logs and temp dirs after the failure, timeout and crash paths. | 1, 2, 7 |
| R-15 | **Malicious files** (decompression bombs, malformed images exploiting decoders). | 2 | 4 | 8 | Pixel/size limits, decoding inside the worker (crash isolation; the supervisor replaces a crashed worker), patched Pillow/OpenCV, non-root read-only container. | 2, 8 |
| R-16 | **Secret leak** (bot token or `PSEUDONYM_KEY`). | 2 | 5 | 10 | Env/secret file only, `.gitignore`, never logged. Rotate the token via BotFather. Rotating `PSEUDONYM_KEY` unlinks pseudonymous rows. | 1 |
| R-17 | **Licence non-compliance**: a transitive AGPL dependency, or model weights whose licence, use restrictions or redistribution terms differ from the code licence (for example CLIP-family checkpoints with model-card restrictions). | 3 | 4 | 12 | Model registry with code licence, weight licence, usage restrictions and redistribution terms verified per exact file (TD-17). The ML classifier stays optional and is dropped if no checkpoint passes. Dependency licence inventory. | 1, 3, 5 |
| R-18 | **Bidi rendering in Telegram clients** differs across platforms: numbers or English words misplaced in Persian lines. | 4 | 2 | 8 | Presentation-only directional marks in template text. A manual rendering matrix on Android, iOS, Desktop and Web in Phase 6, with screenshots. | 6 |
| R-19 | **Digit normalisation corrupts text** (touching non-digit code points). | 1 | 4 | 4 | Translate-table only for the 20 digit code points. Property tests: every non-digit character is unchanged, the function is idempotent, `text_raw` is untouched. | 1, 6 |
| R-20 | **Arabic vs Persian letter forms** (ي/ی, ك/ک) in OCR output confuse users and search. | 4 | 2 | 8 | Optional rule N4, default off, `text_norm` only. PO decision. | 6 |
| R-21 | **Over-claiming**: users read scores or OCR confidence as guarantees. | 3 | 3 | 9 | "Estimate" labels, explicit disclaimer lines, factor explanations. | 6 |
| R-22 | **Scope creep** (PDF, translation, ID verification). | 3 | 3 | 9 | Non-goals in the vision document. New requests go to the backlog after Phase 8. | all |
| R-23 | **Test data scarcity** for real Persian documents. | 4 | 3 | 12 | Synthetic generation with Persian fonts. The PO supplies anonymised samples. Never commit sensitive images. | 3, 7 |
| R-24 | **Docker image size** on a small disk. | 3 | 2 | 6 | Slim base, headless OpenCV, only the selected engine's runtime, multi-stage build, prune old images. | 1, 8 |
| R-25 | **The Arabic-script-model-for-Persian hypothesis is false**: the dictionary lacks `پ چ ژ گ` or Persian digits, or accuracy on Persian is poor. | 3 | 5 | 15 | Inspect dictionaries before benchmarking. Measure Persian CER/WER. Tesseract `fas` and other Persian-specific models are equal candidates. Do not select on reputation. | 3 |
| R-26 | **Runaway or orphaned worker processes** after a timeout or crash (native code ignoring cancellation, or child helper processes surviving), consuming CPU/RAM and holding temp files. | 3 | 4 | 12 | Supervisor with process groups, `SIGTERM`→`SIGKILL` of the group, confirmed exit before cleanup and replacement, parent-death signal, `init: true`, `pids_limit`. Tests that assert no surviving PIDs. Residual: uninterruptible (`D`-state) I/O, made unlikely by tmpfs. | 2, 7 |
| R-27 | **Re-identification of pseudonymous data**: HMAC user keys can be re-linked by anyone holding the key. Per-user counters are personal data. | 2 | 3 | 6 | Keyed HMAC (not a stored salt), key kept as a secret, minimal fields, no image class in per-user events, retention limits, user deletion button, backup rotation. Documented as pseudonymous, never called anonymous. | 1, 2, 8 |
| R-28 | **Directional control characters pollute copied text**, so users copy invisible marks along with extracted text. | 3 | 2 | 6 | Marks only in generated template text. Tests assert that `text_raw`, `text_norm`, the extracted-text section and the TXT contain no inserted bidi controls. | 6 |

## Model limitations to communicate to users

- OCR confidence is the model's self-reported certainty, not measured accuracy.
- Very small, decorative, curved or handwritten text may be missed or misread.
- Image categories are broad guesses from rules (and, if enabled, a local model). The bot does not "understand" the image.
- Quality findings are estimates from signal measurements and can be wrong on artistic or unusual images.
