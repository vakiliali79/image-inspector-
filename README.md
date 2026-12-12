# Image Inspector

A self-hosted Telegram bot that extracts information from Persian financial images (bank
receipts, bank cards, payment screenshots) with the **DeepSeek vision API** and replies
in Persian. The results are **unverified information only**. The bot never verifies a transfer,
authenticates a receipt, confirms settlement, authorises a payment, creates a transaction
or changes a balance.

**Status:** DeepSeek migration ([docs/phases/DEEPSEEK_MIGRATION.md](docs/phases/DEEPSEEK_MIGRATION.md)).
The local OCR system (Tesseract OCR, image-quality analysis and rule-based classification,
Phases 3–6) is **retired** and removed from the code; its documents remain only as
history. Extraction accuracy with real images has **not** been measured.

How it works: the bot accepts photos and image files, validates them, and sends them to
an isolated, killable worker process. The worker decodes the image, applies the EXIF
rotation, strips metadata, keeps the original resolution up to `VISION_MAX_SIDE`, and
re-encodes it as JPEG. The bot sends that JPEG, and nothing else from the user, to
`deepseek-flash` over HTTPS (`DEEPSEEK_BASE_URL`, Chat Completions). There is no OCR
before or after the call, no routing by image type and no fallback provider. The model
answers in natural Persian text, with no fixed format. It is asked to report every readable
piece of information (bank receipt fields first) and to mark unclear values. It must never
guess digits or invent values, and must keep masks as shown. The bot shows that text
as it is, split safely into Telegram messages, followed by a financial-safety disclaimer.
Very long answers, or any answer when `/settings` asks for it, also come as a `.txt` file. API errors (invalid key, no
balance, rate limit, timeout, network, empty answer, image too large) are answered with
a clear Persian message.

**Privacy:** images, including bank receipts and cards, leave the server and are processed by
DeepSeek, an external service. DeepSeek's API guides do not state its retention or training
policy. Nothing from the image or the answer is stored or logged by the bot.

**Phase 7 (development branch, not accepted, not deployed):** optional encrypted, per-user
storage of images and pass-1 text with Recently Deleted, purge, delete-all, a deletion
ledger, expiring encrypted backups and cryptographic erasure through daily KMS key
versions. It is off unless `STORAGE_ENABLED=true`. Production also needs the separate key-holder
container, the self-hosted OpenBao KMS and `DATA_READ_GID` (P15, prepared, not deployed:
[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md), owner guide
[docs/DEPLOYMENT_FA.md](docs/DEPLOYMENT_FA.md)). See
[docs/phases/PHASE_7.md](docs/phases/PHASE_7.md), [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md)
and [docs/OPERATIONS.md](docs/OPERATIONS.md).

## Requirements

- Python 3.12 and [uv](https://docs.astral.sh/uv/) for local development.
- Docker with BuildKit and Docker Compose v2 for container builds (optional).
- Linux. The temp-file code relies on POSIX permissions and `O_NOFOLLOW`; worker
  supervision relies on `prctl` and `/proc`.
- A DeepSeek API key (`DEEPSEEK_API_KEY`) for image analysis. Without it the bot starts
  and replies "not configured" to every image.
- Outbound HTTPS to `api.telegram.org` and `api.deepseek.com`.

## Setup

```sh
make sync                     # create .venv with the pinned runtime + dev dependencies
cp .env.example .env          # then edit .env (it is git-ignored)
python3 -c "import secrets; print(secrets.token_hex(32))"   # value for PSEUDONYM_KEY
# set DEEPSEEK_API_KEY in .env (never commit it)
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
| `make self-check` | start the workers, prepare one generated image, stop (never contacts Telegram or DeepSeek) |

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
with a reason when Docker or the built test image is unavailable. The tests never call
the DeepSeek API: the HTTP call is replaced by fakes.

## Docker

```sh
make docker-build             # runtime image image-inspector:deepseek (non-root uid 10001)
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

The image contains no OCR engine and no model files. At run time the container needs
outbound HTTPS to Telegram and DeepSeek only. Behind a TLS-intercepting proxy, pass its CA bundle as the build secret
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
│   ├── messages_fa.py       # Persian user texts and error messages
│   ├── storage_bridge.py    # bot side of secure storage (P7; only with STORAGE_ENABLED)
│   └── vision_fa.py         # Persian rendering of the DeepSeek extraction
├── workers/
│   ├── supervisor.py        # WorkerSupervisor: spawn, deadlines, RSS cap, kill, replace
│   ├── worker_main.py       # race-safe worker start-up and job loop
│   ├── helpers.py           # the only way to run helper subprocesses (exec launcher)
│   ├── protocol.py          # JSON messages bot <-> worker
│   ├── procutil.py          # /proc reading, safe group signalling
│   └── recovery.py          # startup recovery sweep (recovery only)
├── pipeline/
│   ├── stub.py              # decode + sanitise + basic metadata (shared, tests)
│   └── vision_prep.py       # worker pipeline: fit + re-encode the JPEG sent to DeepSeek
├── vision/
│   ├── client.py            # DeepSeek Chat Completions client, error mapping, retries
│   └── prompt.py            # extraction instructions (free Persian text answer)
├── crypto/aead.py           # AES-256-GCM sealing with AAD (P7)
├── kms/                     # KeyManager adapter + dev/test KMS emulator (refused in production)
├── keyholder/               # key-holder process: sole holder of epoch keys and KMS credential
├── clock.py, epochs.py      # system/test clock; epoch schedule (S_e, limits, retention)
├── ipc.py                   # framed Unix-socket messages, peer credentials
├── pricing.py               # pricing versions, cost estimates, pricing CLI
├── storage/
│   ├── db.py                # SQLite: settings, pseudonymous counters, retention
│   ├── migrate.py, migrations/  # forward-only migrations, pre-migration copies
│   ├── keys.py              # key service, daily roll, invariant/repair check
│   ├── vault.py, blobs.py   # per-user encrypted repository, Recently Deleted, purge, quota
│   ├── ledger.py            # MAC-chained deletion ledger (two copies)
│   ├── backup.py, offsite.py, restore.py  # backup sets, verifier, restore tool
│   └── secure.py            # start-up, maintenance mode, schedule, alerts
├── security/
│   ├── pseudonym.py         # HMAC-SHA256 user keys (pseudonymous, not anonymous)
│   ├── tempfiles.py         # job/worker temp dirs, safe cleanup, stale sweep
│   └── validation.py        # magic bytes, pixel limits, EXIF transpose, metadata strip
└── report/
    ├── digits.py            # Persian/Arabic-Indic → ASCII digits
    └── layout.py            # Telegram HTML messages and the .txt attachment
tests/                       # pytest + hypothesis; tests/support/ has the fake Telegram
                             # session, stub pipelines and the containment harness
docker/Dockerfile            # deps, runtime, test (no OCR engine, no models)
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
- [Phases 3–6 notes](docs/phases/PHASE_3.md) (retired OCR system, history only)
- [DeepSeek migration](docs/phases/DEEPSEEK_MIGRATION.md)
- [Phase 7 notes](docs/phases/PHASE_7.md) (secure storage and deletion lifecycle)
- [Owner runbook (Persian)](docs/OWNER_RUNBOOK_FA.md)
- [Threat model](docs/THREAT_MODEL.md)
- [Operations (draft)](docs/OPERATIONS.md)
- [Third-party licences](THIRD_PARTY_LICENSES.md)
