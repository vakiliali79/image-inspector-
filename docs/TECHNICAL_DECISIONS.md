# Image Inspector — Technical Decisions

> **Superseded in part (2026-12-09): DeepSeek migration.** The local OCR system (Tesseract,
> image-quality analysis, rule-based classification, the OCR report) is **retired** and has been
> removed from the code. Every image is now analysed by the external DeepSeek vision API
> (`deepseek-flash`), with no OCR and no fallback. Wherever this document describes local-only
> processing, "no paid AI APIs", OCR engines, OCR models or OCR settings, that text is
> history only. The current design is in
> [phases/DEEPSEEK_MIGRATION.md](phases/DEEPSEEK_MIGRATION.md).

Status: Phase 0 (revision 3). Each decision has a status:
- **Proposed** — the default we will build with unless the owner objects.
- **To benchmark** — the choice is made by measurement in the named phase. No default is assumed.
- **To verify** — facts (licences, versions, model contents) must be checked against primary sources before use.
- **Pending input** — blocked on owner answers (see `PROJECT_VISION.md` §8).

Licence statements below are planning-time recollections, **not verified facts**. Every dependency and model is verified against the exact pinned version or checkpoint before use (TD-17, `THIRD_PARTY_LICENSES.md`, `models/MANIFEST.json`). Nothing has been installed or downloaded in Phase 0.

---

## TD-01 Language runtime: Python 3.12 — Proposed

- **Why**: required by the brief; mature CV/OCR ecosystem.
- **Risk**: native ML wheels sometimes lag new Python versions. In Phase 1, verify cp312 wheels for every candidate OCR runtime (`onnxruntime`, `paddlepaddle`) on the VPS CPU architecture. If they are missing, the fallback to 3.11 is a documented trade-off that needs owner approval.
- **Version-specific consequence**: Python 3.12 has no way to terminate a running `ProcessPoolExecutor` task, hence TD-06.

## TD-02 Telegram framework: aiogram 3.x — Proposed (licence to verify)

- Believed MIT-licensed. Actively maintained, asyncio-native, routers, middlewares, FSM, inline keyboards.
- **Alternatives**: python-telegram-bot v21+ (believed LGPLv3). Raw Bot API over httpx (too much plumbing).
- **Mode**: long polling (no inbound port, no TLS certificate). Webhook is a later option.
- **File size**: the cloud Bot API serves downloads up to 20 MB. A self-hosted `telegram-bot-api` server raises this but adds a service. Not in v1 unless the owner requests it.

## TD-03 OCR engine — Decided (owner approval 2026-12-08)

**Decision**: Tesseract 5.3.4 and the Phase 3 OCR architecture are approved; Tesseract is pinned strictly to 5.3.4 and is not upgraded automatically (an upgrade needs a new benchmark and owner approval).

**Phase 3 result** (`docs/phases/PHASE_3.md` §3): **Tesseract 5.3.4** (built from source, minimal, called through `ctypes`) with **`tessdata_fast` 4.1.0 `fas+eng`** and `tessdata` 4.1.0 `osd`, using the project's own line segmentation and per-line recognition. Clean synthetic set: Persian CER 1.5%, English CER 0.1%, mixed 2.7%; p50 559 ms; peak RSS 91 MiB. PaddleOCR 3.8.0 and RapidOCR 3.10.1 (PP-OCRv5 Arabic models) were measured and rejected: no ZWNJ in the dictionary, non-logical output order, Persian CER 8–83%, and 5–30× the memory. EasyOCR was not benchmarked (PyTorch, TD-15). Tesseract 5.5.x was rejected (drops Persian lines); the apt package and `tesserocr` were rejected (GPL JBIG-KIT via libtiff). The Phase 0 planning text follows.

Persian is the primary language. Persian support of every candidate is a **hypothesis until measured**.

| Candidate | Licence (to verify per version and model) | Persian: hypothesis to test | Footprint (unmeasured estimate) | Notes |
|---|---|---|---|---|
| **RapidOCR (PP-OCR-family models on ONNX Runtime)** | Code believed Apache-2.0; onnxruntime believed MIT; model licences per file | Whether an Arabic-script recognition model is available for it in ONNX form, and whether it handles Persian, is **unverified** | Lighter runtime than PaddlePaddle | Must confirm which exact model files exist, their origin and their conversion provenance. |
| **PaddleOCR (PP-OCR det + Arabic-script rec + English rec)** | Code believed Apache-2.0; model licences per file | **Unverified**: an Arabic-script model may lack Persian-specific letters or perform poorly on Persian | PaddlePaddle runtime is large | The PaddleOCR API changed significantly between major versions, so pin the exact version. Output order must be verified (ARCHITECTURE §6.3). |
| **Tesseract 5 (LSTM) + `fas` + `eng` traineddata** | Engine and tessdata believed Apache-2.0 | A dedicated Persian model exists; quality on photos is **unmeasured** | Light | Benefits from binarisation. Gives word-level confidence and orientation detection. An equal candidate, not just a fallback. |
| EasyOCR | Believed Apache-2.0 | Lists `fa`; unmeasured | Requires PyTorch (heavy) | Low priority because of the PyTorch footprint. Included only if the other three fail. |
| Cloud OCR (Google, Azure…) | Paid | — | — | **Forbidden** by requirement. |

**Before any candidate model is benchmarked**, its model registry entry (TD-17) must be complete. Before it is *selected*, the following must also hold:
- its character dictionary has been inspected for Persian-specific letters (`پ چ ژ گ ک ی`), Persian digits, and the handling of ZWNJ;
- its output order has passed the verification of ARCHITECTURE §6.3.

**Decision basis (Phase 3 benchmark report)**, measured on the same fixture sets for every candidate:
- Persian CER and WER, English CER and WER, and mixed-text CER, on both clean and degraded sets;
- p50/p95 latency per image on a CPU comparable to the target VPS;
- peak RSS per worker;
- output-order correctness;
- licence and redistribution status.

The final engine, models and any two-engine combination strategy are chosen from these measurements and recorded with the owner's approval.

**Persian handwriting**: assumed weak for all free CPU options (risk R-03). Best effort only, always low confidence.

## TD-04 Image processing: Pillow only (Phase 4) — Decided (owner approval 2026-12-09); OpenCV/NumPy not added

- **Phase 4 deviation from the original proposal** (OpenCV headless + NumPy + Pillow): the quality checks are implemented with **Pillow 13.0.0 (already pinned) and the standard library only**, like `ocr/segment.py`. Every metric maps onto Pillow C operations (filters, channel arithmetic, statistics, histograms, resizing); runtime on a 12 MP image is within the 1.5 s target (PHASE_4.md §5). Reasons: no new native code in the worker, no extra licence review or wheel size, no new attack surface on decoded pixels.
- Methods differ from the OpenCV-based plan in ARCHITECTURE §7 where noted there (re-blur ratio instead of Laplacian variance; local-contrast ink mask and projection profile instead of Hough lines).
- Revisit (with owner approval and a licence check: `opencv-python-headless` believed Apache-2.0 for 4.5+, NumPy believed BSD-3) only if a deferred metric (motion blur, noise, perspective, uneven illumination) is taken up and cannot be done reliably with Pillow.

## TD-05 Classification — Decided (Phase 5): rules only; ML optional, only after checkpoint verification and owner approval

- **Rules-based classifier (own code)**: the guaranteed path. It must meet its acceptance criteria with no ML model or ML runtime installed. Default `CLASSIFIER=rules`.
- **Optional zero-shot ML classifier**: candidates to *evaluate* (none is selected):
  - CLIP ViT-B/32 weights released by OpenAI;
  - OpenCLIP checkpoints trained on LAION or other datasets;
  - SigLIP checkpoints;
  - MobileCLIP checkpoints.
- **A code licence does not cover pretrained weights automatically.** For example, the `open_clip` code may be MIT-licensed while individual checkpoints carry their own terms, and model cards can contain use restrictions. As recalled at planning time, OpenAI's CLIP model card describes deployed use cases as out of scope. This must be re-read from the source and assessed.
- **For each exact checkpoint, verify and record** (TD-17):
  1. the code licence (training/inference repository);
  2. the weight licence;
  3. usage restrictions in the model card, acceptable-use policy or paper;
  4. redistribution terms (our Docker image contains the weights, and the ONNX export is a derivative);
  5. training-data notes relevant to deployment;
  6. exact source URL, version or commit, and SHA-256.
- If no checkpoint passes, or the owner does not approve, the ML classifier is not built into the image and the product ships with rules only.
- **Rejected**: YOLO from Ultralytics (believed AGPL-3.0). ImageNet-only classifiers (their label sets don't match our classes, and we have no fine-tuning data).
- PyTorch is not used at runtime. Any export or prompt-embedding precomputation happens in a separate build stage, and only for a verified checkpoint.

**Phase 5 outcome (2026-12-09): rules only; no ML classifier shipped.** Model cards were read from the primary source (Hugging Face model repositories, raw README and LICENSE, fetched 2026-12-09); details in `docs/phases/PHASE_5.md` §3:
- `openai/clip-vit-base-patch32`: the model card states that any deployed use case, commercial or not, is out of scope. **Rejected** for this deployed bot.
- `laion/CLIP-ViT-B-32-laion2B-s34B-b79K`: weights tagged MIT, but the model card repeats that any deployed use case is out of scope and that the dataset is not recommended for industrial products. **Rejected.**
- `apple/MobileCLIP-S0`: Apple AMLR licence, research purposes only. **Rejected.**
- `google/siglip-base-patch16-224`: Apache-2.0, no deployment restriction found in the card; fp32 weights 812,672,320 bytes; training data (WebLi) not public. The **only candidate that passes the licence screen**. Not adopted in Phase 5: it would need an ONNX export (build-time PyTorch), `onnxruntime` and NumPy at runtime (the owner prefers no NumPy), several hundred MB of RAM per worker (not measured), the VPS CPU/RAM are unknown, and there is no real labelled set to show it beats the rules. Adopting it needs an owner decision, a `MANIFEST.json` entry with SHA-256, and measurements on the VPS.
- **Accepted by the owner 2026-12-09** (PHASE_5.md §9): rules only; SigLIP-base remains a separate future owner decision.
- No setting `CLASSIFIER=rules|ml` was added (one mode exists); the setting is `CLASSIFICATION_ENABLED`. The result's `mode` field (`rules`) is reserved for a future mode. No model file was added to `models/MANIFEST.json`.

## TD-06 Worker isolation and timeouts — Proposed

- **Chosen**: a custom `WorkerSupervisor` in the bot process, managing N dedicated `spawn`-context worker processes. Each worker installs `PR_SET_PDEATHSIG` race-safely (the expected parent PID is passed explicitly and checked right after installing the signal) and leads its own process group. Helper subprocesses stay in that group and are started through an exec launcher that repeats the race-safe parent-death set-up, because the signal is not inherited across `fork`. Linux only. Immediate containment when the bot dies comes from the parent-death chain (and, in production, PID-namespace teardown). The startup sweep is recovery only. Processes in uninterruptible `D` state are a documented residual limitation. Deadlines are enforced by `SIGTERM` → grace → `SIGKILL` of the whole process group, followed by confirmation of exit, then cleanup, then replacement (full design in ARCHITECTURE §11).
- **Rejected: `ProcessPoolExecutor` + `asyncio.wait_for`.** On Python 3.12, a timeout cancels only the asyncio wrapper; the running task cannot be cancelled and keeps consuming resources. There is no public API to kill one worker, and an abrupt worker death breaks the whole pool (`BrokenProcessPool`). Python 3.14's `terminate_workers()`/`kill_workers()` are pool-wide and not available on 3.12.
- **Rejected: threads; `signal.alarm` inside the worker.** Neither can interrupt native code.
- **Not introduced: third-party pools with timeouts** (for example `pebble`). Licence and compatibility would need verification, and the supervisor is small.
- **Option**: `WORKER_MODE=per_job` (one fresh process per job) for very-low-RAM tiers, measured in Phase 7.
- Thread caps per worker (`OMP_NUM_THREADS`, OpenCV/ONNX thread settings) so that worker threads × workers ≤ vCPUs.
- Celery/RQ + Redis are rejected for v1: an extra service for a single-VPS bot.

## TD-07 Storage: SQLite via aiosqlite — Proposed

- Holds only settings and pseudonymous counters (ARCHITECTURE §5.2). One file in a volume, WAL mode, with pruning jobs for retention.

## TD-08 Configuration: pydantic-settings — Proposed

- Typed env-var config with validation at startup. Secrets (`BOT_TOKEN`, `PSEUDONYM_KEY`) come from env or Docker secrets files. `.env.example` is committed; `.env` is git-ignored.

## TD-09 Logging and pseudonymisation — Proposed

- stdlib `logging` + JSON formatter. A redaction filter drops message text, captions, filenames and OCR content.
- Users are identified in logs and the database only by `user_key = HMAC-SHA256(PSEUDONYM_KEY, user_id)`. This is **pseudonymous, not anonymous**: the key holder can re-link it, so it is treated as personal data with defined retention (ARCHITECTURE §5.2).
- Correlation ID per job.

## TD-10 Packaging and containers — Proposed

- `pyproject.toml`, dependencies locked with `uv` (or `pip-tools`) with hashes.
- Docker multi-stage build:
  1. *model stage*: fetch the model files listed in `models/MANIFEST.json` from their recorded sources and **fail the build on SHA-256 mismatch**. Optionally export/quantise a *verified* ML checkpoint. Phase 3: implemented as the `fetch` stage (`docker/fetch_verified.py`, which also verifies the Tesseract/Leptonica source tarballs) and a separate `tesseract` build stage whose toolchain never reaches the runtime image.
  2. *runtime stage*: `python:3.12-slim-bookworm`, non-root user, only the runtime libraries the selected engine needs.
- Docker Compose v2 with `init: true`, `mem_limit`, `cpus`, `pids_limit`.
- Models are baked at build time, never downloaded at runtime.

## TD-11 Testing — Proposed

- `pytest`, `pytest-asyncio`, `hypothesis` (property tests for digit normalisation, text-representation rules and non-reordering), `coverage`.
- Synthetic test images generated by code: rendered Persian/English text with Pillow and a Persian font (the font's licence is verified before use; Vazirmatn, believed OFL, is a candidate), programmatically degraded. This gives ground truth for both quality checks and OCR CER/WER, including output-order fixtures.
- Process-supervision tests (Linux) use stub workers that block in native code, run stub helper subprocesses, crash, or exceed the RSS cap. They also kill the bot process (bare and containerised) and inject the parent-death race with a delay hook.
- A small set of real photos supplied by the owner, consented and non-sensitive, kept *outside* git or anonymised.
- Manual Telegram rendering tests on several clients for bidi presentation.

## TD-12 Digit normalisation and text representations — Decided (2026-12-08)

- Two representations per line: `text_raw` (engine output, never modified) and `text_norm` (built by documented rules N0–N4). Full definition in ARCHITECTURE §6.4.
- N1 (digits → ASCII) is mandatory. It uses a `str.maketrans` table for U+06F0–U+06F9 and U+0660–U+0669 only. It is also applied as a final pass over generated report text.
- N2 (`٫` U+066B → `.`, `٬` U+066C → `,`) and N3 (`٪` U+066A → `%`): **approved, on by default** (switchable: `OCR_NORM_SEPARATORS`, `OCR_NORM_PERCENT`). With the shipped `fas` model they never fire, because the model cannot emit these characters.
- N5 (remove LRM U+200E, RLM U+200F, ALM U+061C that the engine inserts): **approved, on by default**, on the strict guarantee that `text_raw` is never modified (tested at result level, `tests/test_ocr_decisions.py`). Implemented in `ocr/normalize.py`.
- Confidence tiers 0.85 / 0.60: **approved provisionally** for continued development. Tesseract confidence is not a calibrated probability or verified accuracy; mapping, boundaries and a descriptive per-tier accuracy report are in PHASE_3.md §4.2 and §6.5. Calibration on real images remains Phase 7 work.
- The report and the TXT attachment use `text_norm`. A labelled raw section in the TXT is optional, default off, pending the owner. It is the only place non-ASCII digits could appear, and it is not part of the report or the normalised text.
- **Owner decision (2026-12-09, Phase 6):** the TXT always ends with two labelled sections, `Normalized OCR Text (text_norm)` then `Raw OCR Text (text_raw)`, each written verbatim. The raw section is the only place non-ASCII digits and engine-returned directional characters appear. The Telegram messages do not include it (PHASE_6.md §3).

## TD-13 Persian letter-form normalisation — Decided: N4 off (2026-12-08)

- N4: Arabic `ي` (U+064A) → `ی` (U+06CC) and `ك` (U+0643) → `ک` (U+06A9). **Off by default (owner decision)**: genuine Arabic text must not be silently converted to Persian letters. It can be enabled with `OCR_NORM_YEH_KAF=true`; it applies only to `text_norm`, never to `text_raw`.
- No other character is changed. ZWNJ (U+200C) and every code point not covered by an enabled rule are preserved. No NFC/NFKC normalisation. No NLP normaliser (for example hazm) in the text path, because such tools rewrite spacing and characters.

## TD-14 Report delivery — Implemented in Phase 6 (awaiting the owner's review)

- Telegram `parse_mode=HTML` (easier escaping than MarkdownV2).
- Split long messages at line boundaries ≤ 4096 characters. If the text is longer than the threshold, send a `.txt` attachment (UTF-8).
- As implemented (PHASE_6.md §3): messages are filled up to 4000 UTF-16 units of HTML source, so they always stay under Telegram's limit. Over-long lines are split at spaces, then characters, before escaping. If the report needs more than 3 messages, the bot sends the report without the text plus the whole report as `image-report.txt` (UTF-8, no BOM, built in memory). The `attach_txt` user setting always adds the file. If report generation fails, the bot sends the Phase 5 plain-text reply.

## TD-15 Things explicitly rejected

| Rejected | Reason |
|---|---|
| Any paid/cloud AI API | Hard requirement |
| AGPL/GPL runtime deps (for example Ultralytics, PyMuPDF; licences believed AGPL, to be confirmed if ever reconsidered) | Licence risk for a hosted service |
| PyTorch at runtime | RAM/disk cost on a CPU VPS |
| LLM, dictionary or spell-check text "correction" | Would invent or alter words. Violates FR-OCR-10 |
| Runtime model downloads | Reproducibility, offline safety, blocked hosts |
| Generic string or character reversal as an RTL fix | Corrupts numbers and Latin runs. Violates logical-order handling (TD-16) |
| `ProcessPoolExecutor` + `asyncio.wait_for` as a timeout mechanism | Cannot stop running native work (TD-06) |

## TD-16 Bidirectional text handling — Proposed

- All stored and produced text is in Unicode logical order. Visual ordering is done by the Telegram client (ARCHITECTURE §6.3).
- No generic reversal. Engines whose output is not in logical order are not selected unless a verified, owner-approved visual-to-logical conversion (rule N0) passes the full fixture suite.
- Segments of one line are ordered geometrically, without reordering characters inside segments (ARCHITECTURE §6.2).
- Directional marks (RLM/LRM, possibly isolates) are inserted only into generated report template text, never into extracted text or the TXT attachment. The exact marks are chosen by the Phase 6 rendering test on Telegram Android, iOS, Desktop and Web.
- Phase 6 status: the rendering test needs the owner's real clients and has not been done, so **no marks are inserted** yet. The report's presentation copy of the extracted text strips bidi controls and LRM/RLM/ALM (tested), so recognised text cannot reorder the message. The verbatim raw section at the end of the TXT (owner decision, TD-12) is the exception: it holds `text_raw` exactly.
- **No bidi library is selected.** Introducing one requires verification of its exact version, licence, Python 3.12 compatibility and maintenance status, plus owner approval.

## TD-17 Model and dependency registry — Proposed (implemented in Phase 3: `models/MANIFEST.json`)

For every model file (OCR detection/recognition/orientation, Tesseract traineddata, optional classifier), the following is recorded in `models/MANIFEST.json` **and verified from primary sources before the model is selected**:

| Field | Example of what is required |
|---|---|
| Exact model name | the published model identifier, not a family name |
| Version | release tag, version number or commit hash |
| Download source | official URL (project release page, official model host) |
| SHA-256 | checksum of the exact file; the build fails on mismatch |
| Code licence | of the repository that publishes and runs the model |
| Weight licence | of the model file itself (may differ from the code licence) |
| Usage restrictions | from the model card, acceptable-use policy or paper |
| Redistribution terms | whether the file may be shipped inside our Docker image |
| Conversion provenance | for converted models (for example ONNX): who converted it, from what, and how |
| Character set (OCR rec) | dictionary contents relevant to Persian/English |
| Verified by / date | the person and date of verification |

Python dependencies are recorded in `THIRD_PARTY_LICENSES.md` with exact version and licence, generated from the lockfile and reviewed by hand for anything unclear.
