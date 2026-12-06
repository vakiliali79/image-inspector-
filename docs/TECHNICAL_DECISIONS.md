# Image Inspector — Technical Decisions

Status: Phase 0. Each decision has a status:
- **Proposed** — the default we will build with unless the owner objects.
- **To benchmark** — the final choice is made by measurement in the named phase.
- **Pending input** — blocked on owner answers (see `PROJECT_VISION.md` §8).

Licence statements reflect the projects' published licences as known at planning time. They will be re-verified against the exact pinned versions in Phase 1 (`THIRD_PARTY_LICENSES.md`). Nothing has been installed or downloaded in Phase 0.

---

## TD-01 Language runtime: Python 3.12 — Proposed

- **Why**: required by the brief; mature CV/OCR ecosystem; supported by aiogram 3, OpenCV, NumPy 2.x and Pillow.
- **Risk**: native ML wheels sometimes lag new Python versions. Before Phase 1 is locked, confirm that `paddlepaddle` (or `onnxruntime`) publishes cp312 wheels for the VPS CPU architecture. If it does not, fall back to 3.11 (documented trade-off).

## TD-02 Telegram framework: aiogram 3.x — Proposed

- **Licence**: MIT. Actively maintained, asyncio-native, routers, middlewares, FSM, inline keyboards.
- **Alternatives**: python-telegram-bot v21+ (LGPLv3, also good). Raw Bot API over httpx (too much plumbing).
- **Mode**: long polling (no inbound port, no TLS certificate). Webhook is a later option.
- **File size**: the cloud Bot API serves downloads up to 20 MB. A self-hosted `telegram-bot-api` server (Boost licence) raises this, but adds a service. Not in v1 unless the owner requests it.

## TD-03 OCR engine — To benchmark (Phase 3); proposed default below

The most important decision. Persian is the primary language.

| Candidate | Licence | Persian | CPU footprint | Notes |
|---|---|---|---|---|
| **PaddleOCR (PP-OCR det + Arabic-script rec + English rec)** | Apache-2.0 (code and models) | Via the Arabic-script recognition model (covers Persian letters). Quality on Persian is *unverified* for our data. | Mobile models are small (tens of MB). The PaddlePaddle runtime is heavy (~500 MB+ installed). | Best-in-class detection, angle classifier, layout tools. The PaddleOCR 3.x API changed significantly from 2.x, so pin the version. Historical issue: Arabic output in visual order. |
| **RapidOCR (PaddleOCR models on ONNX Runtime)** | Apache-2.0; onnxruntime MIT | Same models as above (after ONNX conversion) | Much lighter runtime than PaddlePaddle. Good CPU performance. | Strong option to cut RAM/disk. Must confirm that Arabic/Persian recognition models are available or convertible. |
| **Tesseract 5 (LSTM) + `fas` + `eng` traineddata** | Apache-2.0 (engine and tessdata) | Dedicated Persian model; decent on clean printed text; weak on photos and layout. | Very light (~100-200 MB RAM) | Needs good binarisation. Gives word-level confidence and good OSD for orientation. Useful as fallback/cross-check. |
| EasyOCR | Apache-2.0 | Supports `fa` | Requires PyTorch (~1 GB+ RAM/disk) | Heavier, slower on CPU. Not preferred. |
| Cloud OCR (Google, Azure…) | Paid | — | — | **Forbidden** by requirement. |

**Proposed default**: PP-OCR detection plus Arabic-script and English recognition, served through **RapidOCR/ONNX Runtime if the Persian models work there, otherwise through PaddleOCR itself**, with **Tesseract `fas+eng` as a pluggable secondary engine**. The Phase 3 benchmark (CER/WER on a labelled Persian/English set, latency, peak RSS) picks the primary engine and decides whether a per-line "best of two engines" mode is worth its cost.

**Persian handwriting**: none of the free CPU options is reliable. It is treated as best effort, always low confidence (see risk R-03).

## TD-04 Image processing: OpenCV (headless) + NumPy + Pillow — Proposed

- `opencv-python-headless` (Apache-2.0 since 4.5): no GUI dependencies, smaller image. NumPy (BSD-3). Pillow (MIT-CMU/HPND) for safe decoding, EXIF and format detection.
- Possibly scikit-image (BSD-3) for specific metrics. Avoid it if OpenCV suffices (image size).

## TD-05 Classification — Proposed: rules always; optional CLIP-ONNX

| Option | Licence | RAM | Pros | Cons |
|---|---|---|---|---|
| **Rule-based (OCR features + colour + layout + keywords)** | own code | ~0 | Explainable, free, good for document subtypes | Weak on photo subtypes |
| **CLIP ViT-B/32 (OpenAI or LAION/OpenCLIP weights) image encoder in ONNX, zero-shot** | MIT (weights and code, to be verified per checkpoint) | ~300-600 MB | No training, broad categories (photo/poster/chart/screenshot) | Weak on invoice vs receipt; ~0.2-1 s per image on CPU |
| MobileNetV3/EfficientNet ImageNet classifier | Apache-2.0/BSD | small | Fast | ImageNet labels don't match our classes. Needs fine-tuning data we don't have. |
| SigLIP / MobileCLIP | Apache-2.0 / Apple custom licence | varies | Better accuracy per FLOP | Licence and ONNX availability need verification. Candidate later. |
| YOLO (Ultralytics) | **AGPL-3.0** | — | — | **Rejected** (licence). |

Decision: ship **rules** in Phase 5 as the guaranteed path. Implement CLIP-ONNX behind a flag, and enable it only on VPS tiers with enough RAM (see `VPS_REQUIREMENTS.md`). PyTorch is not used at runtime: export and embedding precomputation are done offline at image build time in a separate build stage.

## TD-06 Concurrency model — Proposed

- asyncio bot process + `concurrent.futures.ProcessPoolExecutor` (spawn context), with models loaded in the worker initializer.
- Rejected for v1: Celery/RQ + Redis (an extra service for a single-VPS bot); threads (GIL and native memory accounting).
- Limits library threads per worker (`OMP_NUM_THREADS`, `cv2.setNumThreads`, ONNX `intra_op_num_threads`) to avoid oversubscription: worker threads × workers ≤ vCPUs.

## TD-07 Storage: SQLite via aiosqlite — Proposed

- Holds only settings and aggregate stats. One file in a volume, WAL mode.
- Postgres is unnecessary at this scale. Migration path: SQLAlchemy Core if needed later.

## TD-08 Configuration: pydantic-settings — Proposed

- Typed env-var config with validation at startup. Secrets come from env or Docker secrets files. `.env.example` is committed; `.env` is git-ignored.

## TD-09 Logging: stdlib `logging` + JSON formatter — Proposed

- A redaction filter drops message text and OCR content. User IDs are salted-hashed. Correlation ID per job.
- `structlog` is an acceptable alternative. Keep dependencies minimal.

## TD-10 Packaging and containers — Proposed

- `pyproject.toml`, dependencies locked with `uv` (or `pip-tools`) with hashes.
- Docker multi-stage build:
  1. *model stage*: fetch the pinned model files, verify SHA-256, (optional) export/quantise CLIP and precompute prompt embeddings.
  2. *runtime stage*: `python:3.12-slim-bookworm`, non-root user, only runtime libs (`libgomp1`, `tesseract-ocr` + `fas`/`eng` if the Tesseract engine is enabled).
- Docker Compose v2 for local and prod, with `mem_limit`/`cpus` set.
- **Models are baked at build time**, never downloaded at runtime (offline-safe, reproducible, avoids blocked hosts).

## TD-11 Testing — Proposed

- `pytest`, `pytest-asyncio`, `hypothesis` (property tests for digit normalisation and bidi), `coverage`.
- Synthetic test images generated by code: rendered Persian/English text with Pillow and a Vazirmatn font (OFL licence), then programmatically blurred, darkened, rotated, cropped, JPEG-compressed, etc. This gives ground truth for both quality checks and OCR CER.
- A small set of real photos supplied by the owner, consented and non-sensitive, kept *outside* git or anonymised.
- Bot handler tests with mocked Bot API (aiogram test utilities / a fake session).

## TD-12 Digit normalisation — Proposed

- A `str.maketrans` table for U+06F0–U+06F9 and U+0660–U+0669 → `0`–`9`. Applied (a) to every rendered report string as a final pass, and (b) to the normalised OCR text view.
- `٪` → `%` in report-generated text. Arabic decimal separator `٫` → `.` (configurable).
- The raw OCR text (in the TXT attachment) has two sections, "normalised" (ASCII digits) and optionally "raw". **Default: normalised only**, to satisfy the numeric rule. Pending owner confirmation.

## TD-13 Persian text normalisation — Pending input

- Arabic `ي` (U+064A) → Persian `ی` (U+06CC) and `ك` (U+0643) → `ک` (U+06A9). Recognisers trained on Arabic often output the Arabic forms. This changes code points, not words, but it is still a transformation. Default proposal: apply it in the normalised view; do not apply it in the raw view.
- Preserve ZWNJ (U+200C). Do not use a full NLP normaliser such as hazm in the default path, because it rewrites spacing and characters too aggressively for a "never alter text" rule.

## TD-14 Report delivery — Proposed

- Telegram `parse_mode=HTML` (easier escaping than MarkdownV2).
- Split long messages at line boundaries ≤ 4096 characters. If the text is longer than the threshold, send a `.txt` attachment (UTF-8).

## TD-15 Things explicitly rejected

| Rejected | Reason |
|---|---|
| Any paid/cloud AI API | Hard requirement |
| AGPL/GPL runtime deps (Ultralytics, PyMuPDF, Ghostscript bindings) | Licence risk for a hosted service |
| PyTorch at runtime | RAM/disk cost on a CPU VPS. ONNX Runtime covers our needs. |
| LLM-based "text correction" | Would invent words. Violates FR-OCR-10. |
| Runtime model downloads | Reproducibility, offline safety, blocked hosts |
