# Image Inspector

A self-hosted Telegram bot that inspects images locally (no paid AI APIs). It
extracts Persian and English text, flags unreadable regions, detects image
quality problems and returns a Persian report with ASCII digits.

**Status:** Phase 2 (Telegram bot core) implemented and awaiting owner review.
The bot answers `/start`, `/help`, `/settings` and `/stats` in Persian. It accepts photos
and image files, validates them, and processes them in isolated, killable worker
processes. Workers currently run a **stub** that only reports basic image facts
(format, dimensions, orientation, metadata removed). **No OCR, quality analysis,
classification or report yet** (Phases 3–6). Details, test results, deviations and
limitations: [docs/phases/PHASE_2.md](docs/phases/PHASE_2.md); foundation:
[docs/phases/PHASE_1.md](docs/phases/PHASE_1.md).

## Requirements

- Python 3.12 and [uv](https://docs.astral.sh/uv/) for local development.
- Docker with BuildKit and Docker Compose v2 for container builds (optional).
- Linux. The temp-file code relies on POSIX permissions and `O_NOFOLLOW`; worker
  supervision relies on `prctl` and `/proc`.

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
with a reason when Docker or the built test image is unavailable.

## Docker

```sh
make docker-build             # runtime image image-inspector:phase2 (non-root uid 10001)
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
│   └── stub.py              # Phase 2 stub: decode, sanitise, basic metadata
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
docker/Dockerfile            # runtime and test stages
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
- [Third-party licences](THIRD_PARTY_LICENSES.md)
