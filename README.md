# Image Inspector

A self-hosted Telegram bot that inspects images locally (no paid AI APIs). It
extracts Persian and English text, flags unreadable regions, detects image
quality problems and returns a Persian report with ASCII digits.

**Status:** Phase 4 (image quality analysis) accepted by the owner (synthetic evidence
only; real-photo accuracy not yet measured); Phase 3 (Persian and English OCR) is closed with one accuracy
criterion (exact text, 9/12) outstanding. Phase 5 (image classification) accepted by the owner
(rules only, synthetic evaluation only; no real-world accuracy claimed). Phase 6 (report
engine) is implemented and awaits the owner's review; its manual Telegram rendering test
is still open.
The bot answers `/start`, `/help`, `/settings` and `/stats` in Persian. It accepts photos
and image files, validates them, and processes them in isolated, killable worker
processes, which run **local OCR** (Tesseract 5.3.4 with Persian and English models,
CPU only, no network): it returns basic image facts and the extracted text with ASCII
digits, marking low-confidence words with «(?)» and unreadable parts as «[ناخوانا]».
It also checks image quality locally (blur, exposure, contrast, resolution and text
size, rotation, skew, glare, cut-off text or page edges, JPEG compression) and lists each
problem with severity, a heuristic confidence, where it is, and what to do, separating
detected problems from uncertain indications. Quality analysis only assesses the image:
it never approves or records anything. It then estimates the image type (document or
certificate, invoice or receipt, screenshot, poster, handwriting, chart or table,
natural photo, or unknown) with a local rule-based classifier: no ML model, no network.
The type is advisory: its score is a heuristic, not a probability, and it never approves
or records anything. The reply is a Persian report (Phase 6). It gives a quality score
and a readability score, each an estimate with its main factors, and lists quality
problems with suggestions. It also gives the image type as an estimate, the uncertain
parts, and the full extracted text. It says when a stage did not run, and it states that
it approves or records nothing. Long reports also come as a UTF-8 `.txt` file, built in
memory and never stored; `/settings` chooses short or full detail and can always attach
the file. The file ends with the OCR text twice, in labelled sections: normalised
(`text_norm`), then raw (`text_raw`, exactly as OCR returned it). Details: [docs/phases/PHASE_6.md](docs/phases/PHASE_6.md),
[docs/phases/PHASE_5.md](docs/phases/PHASE_5.md),
[docs/phases/PHASE_4.md](docs/phases/PHASE_4.md),
[docs/phases/PHASE_3.md](docs/phases/PHASE_3.md); earlier phases:
[PHASE_2.md](docs/phases/PHASE_2.md), [PHASE_1.md](docs/phases/PHASE_1.md).

## Requirements

- Python 3.12 and [uv](https://docs.astral.sh/uv/) for local development.
- Docker with BuildKit and Docker Compose v2 for container builds (optional).
- Linux. The temp-file code relies on POSIX permissions and `O_NOFOLLOW`; worker
  supervision relies on `prctl` and `/proc`.
- OCR outside Docker: a Tesseract 5.3.4 shared library built like
  `docker/build_tesseract.sh` and the model files from `models/MANIFEST.json`; point
  `OCR_TESSERACT_LIB` and `OCR_TESSDATA_DIR` at them, or set `OCR_ENABLED=false`. The
  Docker image contains both. Without them the bot refuses to start (exit code 7).

## Setup

```sh
make sync                     # create .venv with the pinned runtime + dev dependencies
cp .env.example .env          # then edit .env (it is git-ignored)
python3 -c "import secrets; print(secrets.token_hex(32))"   # value for PSEUDONYM_KEY
```

`.env.example` contains placeholders only, and the application rejects them. Never
commit `.env` or real tokens. All settings are documented in
[docs/CONFIGURATION.md](docs/CONFIGURATION.md).

## Development and tests

| Command | What it does |
|---|---|
| `make check` | lock-check + lint + typecheck + tests (the full gate) |
| `make lint` / `make format` | ruff lint and format check / auto-format |
| `make typecheck` | mypy, strict |
| `make test` | pytest with branch coverage |
| `make lock` | re-resolve `uv.lock` and regenerate the hashed `requirements*.lock` |
| `make run` | run the bot with `./.env` (long polling; needs a real `BOT_TOKEN`) |
| `make self-check` | start the workers, process one generated image, stop (never contacts Telegram) |

**Logging rule (enforced, fail-closed):** log only declared event identifiers matching
`^[a-z][a-z0-9_.-]{0,63}$`, with data only in fields declared in the event's schema:

```python
declare_event("temp_sweep_done", removed=IntField(0, 10_000_000))  # module level
log_event(logger, logging.INFO, "temp_sweep_done", removed=2)  # emitted
log_event(logger, logging.INFO, "temp_sweep_done", result=text)  # field omitted (counted)
logger.info(f"OCR result: {text}")  # emitted as "[non-event project message omitted]"
```

`log_event()` raises `InvalidEventNameError` for undeclared or malformed events. There is
no free-text field type. Every message from a third-party logger is replaced by
`[third-party message omitted]`. See [docs/phases/PHASE_1.md](docs/phases/PHASE_1.md) §2.

Some tests depend on privileges and are skipped with a reason: one when run as root,
one when run as non-root. Worker and containment tests need Linux. The container
bot-kill test (`tests/test_container_containment.py`) runs on the host and is skipped
with a reason when Docker or the built test image is unavailable. The real-engine OCR
tests (`tests/test_ocr_engine_real.py`) run when the engine is found (in the Docker test
image, or via `II_TEST_TESSERACT_LIB` and `II_TEST_TESSDATA_DIR`) and are skipped with a
reason otherwise; all other OCR tests use hand-made results and need no engine.

## Docker

```sh
make docker-build             # runtime image image-inspector:phase3 (non-root uid 10001)
make docker-test              # test image: suite as uid 10001 on a read-only rootfs, then
                              # the host-side container bot-kill test
make docker-run               # hardened docker run using ./.env
make compose-config           # validate compose.yaml
docker compose up             # same hardening via compose.yaml
```

The container runs read-only, with `init`, all capabilities dropped, `no-new-privileges`,
a `pids_limit`, memory and CPU limits, a private PID namespace, a `0700` tmpfs for
temporary files and a named volume for the SQLite database. The limits in
`compose.yaml` are **placeholders** (`MEM_LIMIT`, `CPUS`, `PIDS_LIMIT`, `TMPFS_SIZE`),
not measured values. Worker containment L1–L3 is implemented and tested on Linux
(results in [PHASE_2.md](docs/phases/PHASE_2.md) §4).

The build downloads the Tesseract/Leptonica sources and the OCR models listed in
`models/MANIFEST.json` and fails on any SHA-256 mismatch; nothing is downloaded at run
time. Behind a TLS-intercepting proxy, pass its CA bundle as the build secret
`build_ca` (`--secret id=build_ca,src=<bundle>`).

## Project structure

```
image_inspector/
├── __main__.py              # `python -m image_inspector` shim (no import side effects)
├── cli.py                   # entry point: run the bot, or --self-check
├── config.py                # settings + validation
├── errors.py                # error codes and exceptions
├── logging_setup.py         # fail-closed logging: declared events, correlation IDs
├── log_fields.py            # strict field schemas for log events
├── bot/
│   ├── app.py               # lifecycle: start-up, polling, maintenance, shutdown
│   ├── handlers.py          # routers, access control, error boundary, image flow
│   ├── intake.py            # pre-checks and capped download into a job dir
│   ├── limits.py            # rate limit, one job per user, bounded queue
│   └── messages_fa.py       # all Persian user texts
├── workers/
│   ├── supervisor.py        # WorkerSupervisor: spawn, deadlines, RSS cap, kill, replace
│   ├── worker_main.py       # race-safe worker start-up and job loop
│   ├── helpers.py           # the only way to run helper subprocesses (exec launcher)
│   ├── protocol.py          # JSON messages bot <-> worker
│   ├── procutil.py          # /proc reading, safe group signalling
│   └── recovery.py          # startup recovery sweep (recovery only)
├── pipeline/
│   ├── stub.py              # decode + sanitise + basic metadata (used with OCR_ENABLED=false)
│   └── ocr_pipeline.py      # Phase 3 worker pipeline: load models before READY, run OCR
├── ocr/
│   ├── tesseract_capi.py    # ctypes binding to the Tesseract C API (memory buffers only)
│   ├── engine.py            # orientation, scaling, per-line recognition, retries, ordering
│   ├── segment.py           # binarisation, deskew, columns, text-line segmentation
│   ├── ink.py               # Otsu threshold and ink masks
│   ├── layout.py            # tiers, unreadable regions, blocks, reading order
│   ├── script.py            # script and direction of words and lines
│   ├── normalize.py         # text_norm rules N1-N5 (text_raw is never modified)
│   └── result.py            # OCR result schema v1 (strictly validated JSON)
├── storage/
│   └── db.py                # SQLite: settings, pseudonymous counters, retention
├── security/
│   ├── pseudonym.py         # HMAC-SHA256 user keys (pseudonymous, not anonymous)
│   ├── tempfiles.py         # job/worker temp dirs, safe cleanup, stale sweep
│   └── validation.py        # magic bytes, pixel limits, EXIF transpose, metadata strip
└── report/
    └── digits.py            # Persian/Arabic-Indic → ASCII digits
tests/                       # pytest + hypothesis; tests/support/ has the fake Telegram
                             # session, stub pipelines and the containment harness
docker/Dockerfile            # fetch (verified downloads), tesseract build, runtime, test
docker/build_tesseract.sh    # minimal Tesseract + Leptonica build (no codecs, no network)
docker/fetch_verified.py     # download + size/SHA-256 check for the build
models/MANIFEST.json         # model and source registry (URLs, SHA-256, licences)
tools/ocr_bench/             # benchmark set generator, runners, scorer, test fixtures
compose.yaml                 # hardened service definition
pyproject.toml, uv.lock, requirements.lock, requirements-dev.lock
docs/                        # Phase 0 plan, configuration reference, phase notes
THIRD_PARTY_LICENSES.md      # dependency versions and licences
```

## Documents

- [Project vision](docs/PROJECT_VISION.md) (includes open questions for the owner)
- [Requirements](docs/REQUIREMENTS.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Roadmap](docs/ROADMAP.md)
- [Technical decisions](docs/TECHNICAL_DECISIONS.md)
- [Risk register](docs/RISK_REGISTER.md)
- [Acceptance criteria](docs/ACCEPTANCE_CRITERIA.md)
- [VPS requirements](docs/VPS_REQUIREMENTS.md)
- [Configuration reference](docs/CONFIGURATION.md)
- [Phase 1 notes](docs/phases/PHASE_1.md)
- [Phase 2 notes](docs/phases/PHASE_2.md)
- [Phase 3 notes](docs/phases/PHASE_3.md)
- [Third-party licences](THIRD_PARTY_LICENSES.md)
