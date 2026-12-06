# Image Inspector — Risk Register

Scales: Likelihood (L) and Impact (I) are rated 1-5. Score = L × I. Owner is "dev" (development) or "PO" (product owner) unless stated.

| ID | Risk | L | I | Score | Mitigation | Phase |
|---|---|---|---|---|---|---|
| R-01 | **Persian OCR accuracy is lower than expected** with free CPU models, especially on photos (vs scans), small fonts and stylised poster fonts. | 4 | 5 | 20 | Benchmark several engines on a labelled Persian set before committing (TD-03). Allow a best-of-two-engines mode. Preprocessing (deskew, contrast/CLAHE, upscaling small text). Honest confidence marking. Set user expectations in `/help`. | 3, 7 |
| R-02 | **RTL logical-order errors**: the recogniser outputs reversed or visual-order Arabic-script text; mixed fa/en/digit lines come out jumbled. | 4 | 4 | 16 | Dedicated `bidi.py` with tests on known strings, mixed-line fixtures, and only the parts of the Unicode bidi algorithm we need (see note below). | 3 |
| R-03 | **Handwritten Persian** is essentially unsupported by free CPU models. | 5 | 3 | 15 | Declare it best effort. Classify handwriting and report low confidence. Never present it as verified. PO to accept (open question 6). | 3, 5 |
| R-04 | **Unknown VPS resources**: too little RAM or CPU, no AVX, or an ARM CPU without compatible wheels. | 3 | 5 | 15 | Tiered model configuration (`VPS_REQUIREMENTS.md`). Prefer ONNX Runtime (broad architecture support). Verify wheels in Phase 1 before writing OCR code. PO to provide specs. | 0, 1 |
| R-05 | **Telegram reachability**: if the VPS is in a network where Telegram is filtered, the bot cannot reach `api.telegram.org`. | ? | 5 | — | Ask the PO (open question 2). Options: VPS outside the filtered network, or a configured outbound proxy (aiogram supports a proxy via aiohttp-socks). | 0, 8 |
| R-06 | **Model/package hosts blocked or unstable** from the VPS (Paddle BOS, Hugging Face, PyPI). | 3 | 3 | 9 | Build images where the network allows, then transfer the image (`docker save`/registry). Pin checksums. Models are baked into the image. | 1, 8 |
| R-07 | **PaddlePaddle/PaddleOCR API churn** (major 2.x→3.x changes) and a heavy runtime. | 3 | 3 | 9 | Pin exact versions. Wrap behind the `OcrEngine` interface. Prefer RapidOCR/ONNX if it is equivalent in quality. | 3 |
| R-08 | **Telegram photo compression** reduces OCR quality (photos are re-encoded and downscaled). | 5 | 3 | 15 | Detect compressed photos and recommend sending as a file (FR-BOT-06). The resolution check reports the low text height. | 2, 4 |
| R-09 | **20 MB download limit** of the cloud Bot API. | 2 | 2 | 4 | Clear error message. A self-hosted Bot API server is an optional later step. | 2 |
| R-10 | **CPU contention and latency** under concurrent use, starving other VPS services. | 3 | 4 | 12 | Bounded queue, worker count, thread caps, Compose `cpus`/`mem_limit`, per-user rate limits, hard timeouts. | 2, 7, 8 |
| R-11 | **Memory growth / leaks** in native libraries over long uptime. | 3 | 3 | 9 | Worker recycling (`max_tasks_per_child`), RSS monitoring in Phase 7 soak tests, container memory limit with restart. | 7 |
| R-12 | **Quality metrics misfire** (for example a dark-themed screenshot flagged as underexposed, a white page flagged as overexposed, bokeh photos flagged as blurry). | 4 | 3 | 12 | Context-aware thresholds (use the class: screenshot or photo), evaluate blur on text regions, wording as estimates, calibration in Phase 7. | 4, 7 |
| R-13 | **Classification confusions** (invoice vs receipt vs document; poster vs advertisement). | 4 | 2 | 8 | Keyword evidence, merge near-identical classes in the report wording, show alternatives, "uncertain" fallback. | 5 |
| R-14 | **Privacy leakage via logs, crash dumps or temp files** (ID documents are sensitive). | 2 | 5 | 10 | Redaction filter, no content logging, `finally` cleanup plus a sweeper, tmpfs, tests that scan logs and temp dirs after the failure paths. | 1, 2, 7 |
| R-15 | **Malicious files** (decompression bombs, malformed images exploiting decoders). | 2 | 4 | 8 | Pixel/size limits, decode in the worker process (crash isolation), keep Pillow/OpenCV patched, non-root read-only container. | 2, 8 |
| R-16 | **Bot token leak**. | 2 | 5 | 10 | Env/secret file only, `.gitignore`, never logged, rotate via BotFather if exposed. | 1 |
| R-17 | **Licence non-compliance** (a transitive AGPL dependency, model weights with a non-commercial licence). | 2 | 4 | 8 | Licence inventory, a review of every model card, reject non-permissive models (TD-15). | 1, 3, 5 |
| R-18 | **Bidi rendering in Telegram clients** differs across platforms (Android/iOS/Desktop): numbers or English words misplaced in Persian lines. | 4 | 2 | 8 | Use LRM/RLM marks, test rendering manually on at least 2 clients, keep lines simple. | 6 |
| R-19 | **Digit normalisation corrupts text** (for example touching non-digit code points). | 1 | 4 | 4 | Translate-table only for the 20 digit code points. Hypothesis property tests: every non-digit character is unchanged and the function is idempotent. | 1 |
| R-20 | **Arabic vs Persian letter forms** (ي/ی, ك/ک) in OCR output confuse users and search. | 4 | 2 | 8 | Optional normalisation in the normalised view (TD-13). PO decision. | 6 |
| R-21 | **Over-claiming**: users read scores or OCR confidence as guarantees. | 3 | 3 | 9 | "Estimate" labels, explicit disclaimer lines, factor explanations. | 6 |
| R-22 | **Scope creep** (PDF, translation, ID verification). | 3 | 3 | 9 | Non-goals in the vision document. New requests go to the backlog after Phase 8. | all |
| R-23 | **Test data scarcity** for real Persian documents (privacy limits on sharing real IDs and invoices). | 4 | 3 | 12 | Synthetic generation with Persian fonts, the PO supplies anonymised samples, never commit sensitive images. | 3, 7 |
| R-24 | **Docker image size** (PaddlePaddle + OpenCV + models ≈ 1.5-3 GB) on a small disk. | 3 | 2 | 6 | Slim base, headless OpenCV, ONNX instead of Paddle where possible, multi-stage build, prune old images. | 1, 8 |

Note on R-02: if a bidi library is needed, its licence must be checked (`python-bidi` is LGPL-3.0; it may be acceptable as an unmodified dynamic dependency, but our preference is a small, tested in-house implementation of the parts we need).

## Model limitations to communicate to users

- OCR confidence is the model's self-reported certainty, not measured accuracy.
- Very small, decorative, curved or handwritten text may be missed or misread.
- Image categories are broad guesses from local models and rules. The bot does not "understand" the image.
- Quality findings are estimates from signal measurements and can be wrong on artistic or unusual images.
