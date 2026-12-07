# Image Inspector — Configuration Reference

Status: implemented in Phase 1 (`image_inspector/config.py`).

Settings come from **environment variables** (names are case-insensitive, no prefix) and,
optionally, from a **secrets directory** with one file per setting, named after the setting
in lower case (for example `/run/secrets/bot_token`). Environment variables take precedence
over secret files. `/run/secrets` is used automatically when it exists.

No `.env` file is read by the application itself. For local runs use `make run` (which
calls `uv run --env-file .env`), or Compose's `env_file`. `.env` is git-ignored;
`.env.example` contains placeholders only, and those placeholders are rejected at startup.

All numeric defaults are **configurable starting values, not measurements** of any VPS.
They will be revisited with real measurements in Phase 7 (`VPS_REQUIREMENTS.md`).

When validation fails, the application prints the field names and the reasons, never the
values, and exits with code `2`.

## Secrets (required)

| Variable | Type | Default | Rules |
|---|---|---|---|
| `BOT_TOKEN` | secret string | — (required) | Telegram bot token from @BotFather. Must match `<5–20 digits>:<30–64 of A-Z a-z 0-9 _ ->`. Values starting with `REPLACE` (the `.env.example` placeholder) are rejected. Never logged; it is also scrubbed from all log output. |
| `PSEUDONYM_KEY` | secret string | — (required) | Secret key for HMAC-SHA256 user pseudonymisation. At least 32 bytes (UTF-8) and at least 8 distinct characters. Placeholder values are rejected. Must differ from `BOT_TOKEN`. Generate with `python3 -c "import secrets; print(secrets.token_hex(32))"`. Rotating it unlinks all stored pseudonymous data (Phase 2+). |

## Environment and logging

| Variable | Type | Default | Rules |
|---|---|---|---|
| `APP_ENV` | `development` \| `test` \| `production` | `development` | `production` enables stricter combinations (below). The Docker image sets `production`. |
| `LOG_LEVEL` | `DEBUG` \| `INFO` \| `WARNING` \| `ERROR` \| `CRITICAL` (case-insensitive) | `INFO` | `DEBUG` is rejected when `APP_ENV=production`. |
| `LOG_FORMAT` | `json` \| `console` | `json` | `json` writes one JSON object per line. `console` is a readable single-line form with the same redaction. |

## Temporary storage

| Variable | Type | Default | Rules |
|---|---|---|---|
| `TEMP_ROOT` | absolute path | `<system temp dir>/image-inspector` (development and test only) | Must be absolute, must not contain `..`, and must not be a shared system directory (`/`, `/tmp`, `/var`, `/var/tmp`, `/etc`, `/home`, `/app`, …). Must be set explicitly when `APP_ENV=production`. At startup the path must not contain symlinks, must be a directory owned by the running user, and is set to mode `0700`. The Docker image uses `/app/tmp`. |
| `STALE_DIR_MAX_AGE_SECONDS` | integer, 60–86400 | `600` | Entries in `jobs/` and `workers/` older than this are removed by the stale sweep. Must be at least `2 × JOB_TIMEOUT_SECONDS`, so the sweep can never remove a running job's directory. |

## Limits and concurrency

Phase 1 validates these values and logs them at startup. They are **consumed by later
phases** (job handling and worker supervision start in Phase 2).

| Variable | Type | Default | Rules |
|---|---|---|---|
| `JOB_TIMEOUT_SECONDS` | integer, 5–600 | `60` | Per-image deadline enforced by the future worker supervisor (ARCHITECTURE §11). |
| `WORKER_COUNT` | integer, 1–32 | `1` | Number of analysis worker processes (Phase 2+). Size it from measured RAM per worker (Phase 7). |
| `QUEUE_MAX_SIZE` | integer, 1–1000 | `10` | Bounded job queue length (Phase 2+). |
| `MAX_FILE_SIZE_MB` | integer, 1–20 | `20` | Upload size limit. 20 MB is the Telegram cloud Bot API download limit. |
| `MAX_IMAGE_PIXELS` | integer, 1,000,000–200,000,000 | `40000000` | Decompression-bomb guard for image decoding (Phase 2+). |

## Invalid combinations (rejected at startup)

- `PSEUDONYM_KEY` equal to `BOT_TOKEN`.
- `STALE_DIR_MAX_AGE_SECONDS < 2 × JOB_TIMEOUT_SECONDS`.
- `APP_ENV=production` with `LOG_LEVEL=DEBUG`.
- `APP_ENV=production` without an explicit `TEMP_ROOT`.

## Compose-only variables (`compose.yaml` interpolation)

These are read by Docker Compose, not by the application. They are placeholders to be
sized for the real VPS.

| Variable | Default | Meaning |
|---|---|---|
| `MEM_LIMIT` | `1g` | Container memory limit. |
| `CPUS` | `1.0` | Container CPU limit. |
| `PIDS_LIMIT` | `64` | Maximum number of processes in the container. |
| `TMPFS_SIZE` | `256m` | Size of the tmpfs mounted at `/app/tmp`. |
