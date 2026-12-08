# Image Inspector

A self-hosted Telegram bot that inspects images locally (no paid AI APIs). It
extracts Persian and English text, flags unreadable regions, detects image
quality problems and returns a Persian report with ASCII digits.

**Status:** Phase 1 (project foundation) implemented and awaiting owner review.
There is **no bot yet**: no Telegram handling, OCR, image analysis, reports, storage
or worker supervision. Phase 1 provides configuration, safe logging,
pseudonymisation, temporary-file handling, digit normalisation and a hardened
container foundation. Details, test results and deviations:
[docs/phases/PHASE_1.md](docs/phases/PHASE_1.md).

## Requirements

- Python 3.12 and [uv](https://docs.astral.sh/uv/) for local development.
- Docker with BuildKit and Docker Compose v2 for container builds (optional).
- Linux. The temp-file code relies on POSIX permissions and `O_NOFOLLOW`.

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
| `make run` | run the placeholder entry point with `./.env` (validates config, prepares temp storage, exits) |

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
one when run as non-root.

## Docker

```sh
make docker-build             # runtime image image-inspector:phase1 (non-root uid 10001)
make docker-test              # test image; runs the suite as uid 10001 on a read-only rootfs
make docker-run               # hardened docker run using ./.env
make compose-config           # validate compose.yaml
docker compose up             # same hardening via compose.yaml
```

The container runs read-only, with `init`, all capabilities dropped, `no-new-privileges`,
a `pids_limit`, memory and CPU limits, a private PID namespace and a `0700` tmpfs for
temporary files. The limits in `compose.yaml` are **placeholders**
(`MEM_LIMIT`, `CPUS`, `PIDS_LIMIT`, `TMPFS_SIZE`), not measured values. Worker
containment (L2/L3) is **not** implemented yet (Phase 2).

## Project structure

```
image_inspector/
├── __main__.py              # placeholder entry point (config check, temp prep, exit)
├── config.py                # settings + validation
├── errors.py                # error codes and exceptions
├── logging_setup.py         # fail-closed logging: declared events, correlation IDs
├── log_fields.py            # strict field schemas for log events
├── security/
│   ├── pseudonym.py         # HMAC-SHA256 user keys (pseudonymous, not anonymous)
│   └── tempfiles.py         # job/worker temp dirs, safe cleanup, stale sweep
└── report/
    └── digits.py            # Persian/Arabic-Indic → ASCII digits
tests/                       # pytest + hypothesis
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
- [Third-party licences](THIRD_PARTY_LICENSES.md)
