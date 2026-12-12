# Image Inspector — Configuration Reference

Status: implemented in Phase 1, extended in Phases 2–6; the OCR settings were removed by the
DeepSeek migration (`image_inspector/config.py`, [`phases/DEEPSEEK_MIGRATION.md`](phases/DEEPSEEK_MIGRATION.md)).

Settings come from **environment variables** (names are case-insensitive, no prefix) and,
optionally, from a **secrets directory** with one file per setting, named after the setting
in lower case (for example `/run/secrets/bot_token`). Environment variables take precedence
over secret files. `/run/secrets` is used automatically when it exists.

No `.env` file is read by the application itself. For local runs use `make run` (which
calls `uv run --env-file .env`), or Compose's `env_file`. `.env` is git-ignored;
`.env.example` contains placeholders only, and those placeholders are rejected at startup.

All numeric defaults are **configurable starting values, not measurements** of any VPS.
They will be revisited with real measurements in Phase 7 (`VPS_REQUIREMENTS.md`).

Raw Telegram user IDs appear only in `ALLOWED_USER_IDS` and `ADMIN_USER_IDS`. They are
used for access control only; they are never logged (the startup event logs counts) and
never written to the database.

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

## Persistent data

| Variable | Type | Default | Rules |
|---|---|---|---|
| `DATA_DIR` | absolute path | `<working dir>/var/data` (development and test only) | Directory of the SQLite database `image_inspector.sqlite3`. Same path rules as `TEMP_ROOT`. Must be set explicitly when `APP_ENV=production`. Must not be `TEMP_ROOT` or inside it (temp entries are swept), and `TEMP_ROOT` must not be inside it. Created with mode `0700`; the database file has mode `0600`. The Docker image uses `/app/data` (a named volume in Compose). |
| `EVENTS_RETENTION_DAYS` | integer, 1–365 | `30` | `events` rows older than this are pruned. |
| `USAGE_RETENTION_DAYS` | integer, 1–730 | `400` | `user_daily_usage` rows older than this are pruned. 400 days (Plan §9.4): the pseudonymous daily token and cost aggregates outlive the content, so they are kept long enough for a yearly view. They contain no content and no Telegram ID. |
| `SETTINGS_INACTIVE_DAYS` | integer, 1–3650 | `365` | `user_settings` rows not seen for this long are pruned. |
| `GLOBAL_STATS_RETENTION_DAYS` | integer, 1–3650 | `365` | `global_daily_stats` rows older than this are pruned. |

Pruning runs at start-up and then every hour. "Delete my data" in `/settings` removes a
user's settings, daily usage and events at once.

## Secure storage (P7)

Secure private storage of images and results (`docs/phases/PHASE_7.md`). **Off by
default.** When enabled, the bot needs a running key-holder process (`python -m
image_inspector.keyholder`, Compose service `keyholder` in profile `storage`) that it
reaches over `KEYHOLDER_SOCKET`. In production (P15, `docs/DEPLOYMENT.md`) the key holder
must run in its own user ID backed by OpenBao: the settings require `DATA_READ_GID`, and
the bot and the API refuse, on every connection, a key holder whose user ID (`SO_PEERCRED`)
is their own. Turning storage on is an owner step (`docs/DEPLOYMENT_FA.md`).

| Variable | Type | Default | Rules |
|---|---|---|---|
| `STORAGE_ENABLED` | boolean | `false` | Store each image (original and derivatives, encrypted) with its raw extraction text, per user, with a delete button, Recently Deleted (`/deleted`) and delete-all. Needs `KEYHOLDER_SOCKET` and `BACKUP_DIR`; with `APP_ENV=production` also `DATA_READ_GID`. |
| `DATA_READ_GID` | integer ≥ 1 | empty | Group of the separate key-holder process (`10020` in compose.yaml). Set: the data directory becomes `2710` in that group and only the database and its `-wal`/`-shm` files `0640`; everything else stays `0600`/`0700`. The `-wal`/`-shm` files are kept after the last close (a reader in another user ID cannot create them) and the WAL is truncated on close. Empty: `0700`/`0600` as before. The process must be a member of the group. The API, the pricing tool and the restore tool use the same value. |
| `WEBAPP_URL` | `https://` URL with a path | empty | Public address of the Mini App (the API's `/app/` behind the owner's HTTPS proxy). When set, the bot points Telegram's menu button at it on start-up; a failure is logged (`webapp_menu_button`) and ignored. |
| `KEYHOLDER_SOCKET` | absolute path | empty | Unix socket of the key holder. The bot never holds an epoch key or the KMS credential; it asks the key holder to wrap and unwrap per-user keys. |
| `BACKUP_DIR` | absolute path | empty | Local backup volume: encrypted backup sets (one per epoch, deleted at `S_e + 6 days`), the second copy of the deletion ledger and pre-migration database copies. Must be separate from `DATA_DIR` (neither inside the other) and not inside `TEMP_ROOT`. |
| `OFFSITE_DIR` | absolute path | empty | Development/test stand-in for the off-site backup target: each set is also stored there with its expiry, and the target deletes it at `S_e + 6 days` by itself. Same rules as `BACKUP_DIR`. Empty: local sets only. |
| `ROLL_TIME_UTC` | `HH:MM` (UTC) | `00:00` | Daily epoch roll time `R` (`S_e = e × 1 day + R`). Must be the same for the bot, the key holder and the restore tool. |
| `USER_STORAGE_QUOTA_BYTES` | integer, 1 MiB – 1 TiB | `2147483648` (2 GiB) | Per-user storage quota: encrypted sizes of all images not yet purged (Recently Deleted included) plus stored texts. Checked before download and again before storing, so an upload over the quota is refused before any request or cost. |
| `KMS_CREDENTIAL` | — | — | **Refused by the bot.** The KMS credential is given only to the key holder and the restore tool (below). |

### Key holder and restore tool (`python -m image_inspector.keyholder`, `python -m image_inspector.storage.restore`)

These processes read their own settings (`image_inspector/keyholder/config.py`); the bot's
settings above do not apply to them.

| Variable | Type | Default | Rules |
|---|---|---|---|
| `APP_ENV` | `development` \| `test` \| `production` | `development` | `test` requires test credentials (prefix `test-`); `development` and `production` refuse them. `production` refuses the KMS emulator; it accepts `KMS_BACKEND=openbao`. |
| `DATA_DIR` | absolute path | — (required) | The bot's data directory; the key holder reads `epoch_keys` through a read-only connection. |
| `KEYHOLDER_SOCKET` | absolute path | — (required) | Socket path (directory created `0750`, socket `0660`). |
| `KEYHOLDER_ALLOWED_UIDS` | comma-separated user IDs | the key holder's own UID | Peers are checked with `SO_PEERCRED`; others are refused (alert `peer_refused`). |
| `KMS_BACKEND` | `emulator` \| `openbao` | `emulator` | `emulator`: development/test only. `openbao`: the self-hosted OpenBao server (docs/OPENBAO_FA.md). |
| `KMS_EMULATOR_SOCKET` | absolute path | — (required for the emulator) | Socket of `python -m image_inspector.kms.emulator`. |
| `KMS_OPENBAO_SOCKET` | absolute path | — (required for `openbao`) | OpenBao's Unix socket (`/openbao/run/openbao.sock` in Compose). The process must be in the socket's group (10010). |
| `KMS_CREDENTIAL` | secret string, ≥ 16 characters | — (required) | KMS credential (for OpenBao: the `ii-keyholder` token). Read from the environment or, when `/run/secrets` exists, from the secrets file `/run/secrets/kms_credential` (a trailing newline is ignored). Test profile: must start with `test-`. Never logged (registered for redaction). |
| `KMS_TIMEOUT_SECONDS` | float, 0.5–60 | `5.0` | Per KMS request. |
| `ROLL_TIME_UTC` | `HH:MM` | `00:00` | As above; must match the bot. |
| `KEYHOLDER_RECYCLE_SECONDS` | integer, 60–86400 | `86400` | Planned in-memory hand-over to a fresh process (daily). |
| `KEYHOLDER_HANDOVER_RETRY_SECONDS` | integer, 10–3600 | `3600` | Retry interval after a failed hand-over (with an alert each time). |
| `BACKUP_DIR`, `OFFSITE_DIR` | absolute paths | — | Restore tool only: where the sets are. |
| `RESTORE_STAGING_DIR` | absolute path | `BACKUP_DIR/.staging` | Restore tool only: private staging directory (`0700`), removed after each restore. |
| `DATA_READ_GID` | integer ≥ 1 | empty | Restore tool only: the bot's value, so the restored database keeps the key holder's read group. |

### Reaper (`python -m image_inspector.kms.reaper`)

Deletes OpenBao epoch keys whose destruction time (fixed in the key's name) has passed, and
any `ii-e-` key with an invalid name or a destruction time more than 60 days ahead. Its own
settings; nothing else applies to it.

| Variable | Type | Default | Rules |
|---|---|---|---|
| `APP_ENV`, `LOG_LEVEL`, `LOG_FORMAT` | as for the bot | | |
| `KMS_OPENBAO_SOCKET` | absolute path | — (required) | As above. |
| `REAPER_TOKEN` | secret string, ≥ 16 characters | — (required) | The `ii-reaper` token. In Compose: the secrets file `/run/secrets/reaper_token`. Never logged. |
| `REAPER_INTERVAL_SECONDS` | integer, 10–3600 | `300` | Time between passes; at most an hour, far inside the 24-hour destruction contract. |
| `KMS_TIMEOUT_SECONDS` | float, 0.5–60 | `5.0` | Per OpenBao request. |

Compose (profile `kms`) also reads `OPENBAO_MEM_LIMIT` (default `256m`) and `OPENBAO_CPUS`
(default `0.5`) from `.env`.

`II_TEST_CLOCK_FILE` (a simulated clock for the real-process tests) is honoured only with
`APP_ENV=test`.

## Access control

| Variable | Type | Default | Rules |
|---|---|---|---|
| `ALLOWED_USER_IDS` | comma-separated positive integers | empty | Empty = the bot is public. Otherwise only these users (and admins) may use it; others get a polite refusal. At most 10,000 IDs, each below 2^52. |
| `ADMIN_USER_IDS` | comma-separated positive integers | empty | Admins are always allowed and additionally see global counters in `/stats`. Same rules. |

Only private chats are served; messages in groups and channels are ignored.

## Limits and concurrency

| Variable | Type | Default | Rules |
|---|---|---|---|
| `JOB_TIMEOUT_SECONDS` | integer, 5–600 | `60` | Per-image deadline enforced by the worker supervisor (ARCHITECTURE §11). On expiry the worker's whole process group is terminated. |
| `WORKER_COUNT` | integer, 1–32 | `1` | Number of worker processes. Size it from measured RAM per worker (Phase 7). |
| `QUEUE_MAX_SIZE` | integer, 1–1000 | `10` | Jobs that may wait for a worker. Beyond `WORKER_COUNT + QUEUE_MAX_SIZE` jobs in flight, new images are rejected with a "server busy" message. |
| `MAX_FILE_SIZE_MB` | integer, 1–20 | `20` | Upload size limit, checked from Telegram's `file_size` before download and enforced again during download. 20 MB is the Telegram cloud Bot API download limit. |
| `MAX_IMAGE_PIXELS` | integer, 1,000,000–200,000,000 | `40000000` | Decompression-bomb guard: images with more pixels are rejected from the header, before decoding. |
| `MIN_IMAGE_SIDE` | integer, 1–1024 | `32` | Images whose shorter side is smaller are rejected. |
| `RATE_LIMIT_PER_MINUTE` | integer, 1–60 | `5` | Accepted images per user per sliding minute (checked at intake). Since P8 a user may have several images in the queue (`USER_QUEUE_CAPACITY`); provider requests per user are limited by `USER_CONCURRENCY`. |
| `DOWNLOAD_TIMEOUT_SECONDS` | integer, 5–600 | `60` | Deadline for `getFile` plus the download. |
| `SHUTDOWN_GRACE_SECONDS` | integer, 0–300 | `10` | On SIGTERM, in-flight jobs may finish for this long before the workers are terminated. Compose's `stop_grace_period` must be larger (see below). |

## Processing queue, retries and usage limits (P8)

These apply to the provider stage of every job (Plan §19–§20, decision D13). Images are
admitted to a fair round-robin queue at intake; capacity is checked before the download.

| Variable | Type | Default | Rules |
|---|---|---|---|
| `PROVIDER_CONCURRENCY` | integer, 1–16 | `2` | Provider requests in flight at once, over all users. |
| `USER_CONCURRENCY` | integer, 1–4 | `1` | Provider requests in flight at once for one user. |
| `QUEUE_CAPACITY` | integer, 1–10000 | `50` | Unfinished jobs over all users (queued, validating or at the provider). Above it a new image is refused with a "queue full" message. |
| `USER_QUEUE_CAPACITY` | integer, 1–1000 | `10` | Unfinished jobs of one user. Must not exceed `QUEUE_CAPACITY`. |
| `PROVIDER_MAX_RETRIES` | integer, 0–10 | `3` | Automatic retries of one request, only for the retryable classes: connection failed before sending, HTTP 429 (honours `Retry-After`), HTTP 500/502/503 and "aborted"/"insufficient resources" answers. A read timeout or broken connection after sending, and HTTP 504/408, are **never** retried (the provider may have processed and billed it). |
| `PROVIDER_REQUESTS_PER_MINUTE` | integer, 1–10000 | `30` | Global pacing; excess requests wait, they are not refused. |
| `PROVIDER_PASS_DEADLINE_SECONDS` | integer, 30–3600 | `600` | Deadline for all attempts of one pass, cool-downs included. Must be at least `DEEPSEEK_TIMEOUT_SECONDS`. |
| `CIRCUIT_BREAKER_THRESHOLD` | integer, 1–100 | `5` | Consecutive retryable failures that open the breaker. |
| `CIRCUIT_BREAKER_COOLDOWN_SECONDS` | integer, 5–3600 | `60` | Pause of every provider request while the breaker is open (or the `Retry-After` value, if longer). With storage on, the breaker state survives restarts (`queue_state`). |
| `USER_DAILY_IMAGE_LIMIT` | integer, 1–100000 | `50` | Request jobs per user per UTC day. A reused duplicate result costs nothing and does not count. |
| `USER_MONTHLY_IMAGE_LIMIT` | integer, 1–1000000 | `1000` | Request jobs per user per calendar month (UTC). Must be ≥ the daily limit. |
| `USER_MONTHLY_COST_CEILING_USD` | decimal or empty | empty (off) | Per-user monthly cost ceiling. |
| `GLOBAL_DAILY_COST_CEILING_USD` | decimal or empty | empty (off) | Cost ceiling over all users per day. |
| `GLOBAL_MONTHLY_COST_CEILING_USD` | decimal or empty | empty (off) | Cost ceiling over all users per month. |
| `COST_RESERVATION_INPUT_TOKENS` | integer, 100–1000000 | `8000` | Input-token estimate of the worst-case reservation (plus `DEEPSEEK_MAX_TOKENS` output, at the highest price of the pricing version in force). |

Notes:

* Every limit is checked at intake and again just before the request. Jobs in flight are
  counted through in-memory reservations, so parallel uploads cannot overshoot a limit.
* A request whose usage stays unknown keeps its worst-case reservation counted for the
  limits (`cost_reserved_micro`); it is never displayed as a cost.
* If any cost ceiling is set and no pricing version is in force, every request is refused
  (fail closed).
* At 80 % of a per-user limit or ceiling the result carries a Persian warning.
* `RATE_LIMIT_PER_MINUTE` still applies at intake. `QUEUE_MAX_SIZE` and `WORKER_COUNT`
  continue to size the CPU validation workers; the job capacity above is separate.

## Worker supervision

| Variable | Type | Default | Rules |
|---|---|---|---|
| `WORKER_MAX_JOBS` | integer, 1–100000 | `200` | A worker is replaced (recycled) after this many jobs. |
| `WORKER_RSS_LIMIT_MB` | integer, 64–16384 | `1536` | Resident memory cap, summed over the worker's process group (worker + helpers). Exceeding it terminates the worker. A placeholder, not a measured value. |
| `WORKER_KILL_GRACE_SECONDS` | float, 0.1–30 | `2.0` | Time between SIGTERM and SIGKILL to the worker's process group. |
| `WORKER_START_TIMEOUT_SECONDS` | integer, 1–600 | `60` | A worker that does not report READY in time is killed and restarted (at most 3 consecutive failures per slot, then the slot is disabled). |

## DeepSeek vision API

Every image is prepared in the isolated worker and then sent to **one** DeepSeek model.
There is no OCR, no classification-based routing and no fallback provider
([`phases/DEEPSEEK_MIGRATION.md`](phases/DEEPSEEK_MIGRATION.md)). The OCR settings
(`OCR_*`, `QUALITY_ENABLED`, `CLASSIFICATION_ENABLED`) no longer exist; leftover values in
an old `.env` are ignored.

| Variable | Type | Default | Rules |
|---|---|---|---|
| `DEEPSEEK_API_KEY` | secret string | empty (not configured) | DeepSeek platform API key. 16–256 printable ASCII characters; `REPLACE…` placeholders are rejected; must differ from `BOT_TOKEN` and `PSEUDONYM_KEY`. **Optional for startup**: without it the bot runs and answers every image with a Persian "not configured" message (`E_VISION_NOT_CONFIGURED`). Never logged (the startup event logs only `deepseek_api_key_configured`); scrubbed from all log output. Set it only in the server's `.env` or as `/run/secrets/deepseek_api_key`. |
| `DEEPSEEK_BASE_URL` | https URL | `https://api.deepseek.com` | API base; requests go to `<base>/chat/completions`. Must start with `https://`. |
| `DEEPSEEK_MODEL` | string | `deepseek-flash` | The vision model. `deepseek-flash` accepts images; `deepseek-v4-pro` does not. |
| `DEEPSEEK_TIMEOUT_SECONDS` | integer, 10–600 | `180` | Total time for one API request. |
| `DEEPSEEK_MAX_TOKENS` | integer, 512–16384 | `4096` | Output limit for the text answer. A reply cut at this limit is still shown, marked as possibly incomplete. |
| `REVIEW_PASS_ENABLED` | boolean | `true` | Pass 2 (P9): contextual correction, structured extraction and categorization after Section 1, with the same processor and model. Off = the single-section report of earlier phases. Pass 2 is a second, charged request per image; its usage is shown on its own line. |
| `REVIEW_MAX_TOKENS` | integer, 1024–32768 | `8192` | Output limit of the pass-2 JSON answer. Also used for the pass-2 worst-case cost reservation. A cut-off answer that is not valid JSON counts as an unusable pass 2. |
| `VISION_MAX_SIDE` | integer, 1024–8192 | `4096` | The original resolution is kept up to this longest side; larger images are reduced (DeepSeek accepts at most 8192 px per side). |
| `VISION_JPEG_QUALITY` | integer, 60–95 | `92` | Quality of the JPEG sent to the API. It is lowered automatically only if the file would exceed 20 MiB. |

## Mini App API process (P11)

`python -m image_inspector.webapi` runs the API as a **separate process** with its own
settings (`image_inspector/webapi/config.py`). It refuses to start when it can see
`BOT_TOKEN`, `DEEPSEEK_API_KEY` or `KMS_CREDENTIAL` (environment or secrets directory).
In `compose.yaml` (service `api`) it therefore gets no `env_file`: Compose passes only its
own variables, interpolated from `.env`. It waits for the bot to create the database. When
the key holder is not available (storage disabled), the Mini App still opens; data routes
answer `503 storage_unavailable`. `API_HOST` must be loopback only in the `test` profile;
the container binds `0.0.0.0` and Compose publishes it on the host's `127.0.0.1` only.
Owner guide: [DEPLOY_MINIAPP_FA.md](DEPLOY_MINIAPP_FA.md).

| Variable | Default | Meaning |
|---|---|---|
| `WEBAPP_SECRET` | — (required, secret) | 64 lowercase hex characters: `HMAC_SHA256("WebAppData", bot_token)`. Derived by the owner with `python -m image_inspector.webapi derive-secret OUTPUT` (writes a 0600 file, prints nothing secret). |
| `PSEUDONYM_KEY` | — (required, secret) | The same key as the bot (maps Telegram IDs to `user_key`). |
| `ALLOWED_USER_IDS` | empty (everyone) | The same allow-list as the bot. |
| `DATA_DIR` | — (required) | The bot's data directory (shared volume). |
| `KEYHOLDER_SOCKET` | — (required) | The key-holder socket. In production the API refuses a key holder in its own user ID. |
| `DATA_READ_GID` | empty | The same value as the bot (otherwise the API would take the key holder's read access away when it opens the database). |
| `USER_STORAGE_QUOTA_BYTES`, `USER_DAILY_IMAGE_LIMIT`, `USER_MONTHLY_IMAGE_LIMIT`, `USER_MONTHLY_COST_CEILING_USD` | as the bot | Shown by `GET /limits` and `GET /me/storage`; must match the bot's values. |
| `API_HOST` | `127.0.0.1` | Bind address. The test profile accepts only loopback. Compose binds `0.0.0.0` inside the container and publishes the port on the host's loopback only. |
| `API_PORT` | `8081` | Bind port (1024–65535). |
| `API_RATE_LIMIT_PER_MINUTE` | `120` | Requests per user per minute. |
| `API_WRITE_RATE_LIMIT_PER_MINUTE` | `30` | Writes (POST/PATCH/DELETE) per user per minute. |
| `API_IP_RATE_LIMIT_PER_MINUTE` | `600` | Requests per client IP per minute. |
| `API_SESSION_RATE_LIMIT_PER_MINUTE` | `10` | Session starts per client IP per minute. |
| `API_TRUST_FORWARDED_FOR` | `false` | Use the first `X-Forwarded-For` address as the client IP (only behind a trusted reverse proxy, P15). |
| `EXPORT_MAX_IMAGES` | `500` | Images per export (1–5000); a larger selection is refused with `too_many_items` (P12). |
| `EXPORT_MAX_BYTES` | `209715200` (200 MiB) | Size cap of one export (1 MiB–2 GiB): checked on the estimated image bytes before generation (`413 export_too_large`) and on the finished package (status `failed`, `too_large`). The package is built in the API's memory, so the API container needs about twice this much free memory during a generation. |

Export files are written to `DATA_DIR/exports/` (directory 0700, files 0600, encrypted with a
per-export key held only in the API's memory; every file there is deleted when the API starts).

Sessions are held in memory: restarting the API
ends every session (the Mini App signs in again with a fresh `initData`).

## Invalid combinations (rejected at startup)

- `PSEUDONYM_KEY` equal to `BOT_TOKEN`.
- `STALE_DIR_MAX_AGE_SECONDS < 2 × JOB_TIMEOUT_SECONDS`.
- `APP_ENV=production` with `LOG_LEVEL=DEBUG`.
- `APP_ENV=production` without an explicit `TEMP_ROOT`.
- `APP_ENV=production` without an explicit `DATA_DIR`.
- `DATA_DIR` equal to `TEMP_ROOT`, inside it, or containing it.
- An invalid entry in `ALLOWED_USER_IDS` / `ADMIN_USER_IDS` (the error names the variable, not the value).
- `DEEPSEEK_API_KEY` equal to `BOT_TOKEN` or `PSEUDONYM_KEY`.
- `APP_ENV=test` with a `PSEUDONYM_KEY` that does not start with `test-`; any other profile with one that does.
- `KMS_CREDENTIAL` given to the bot.
- `STORAGE_ENABLED=true` without `KEYHOLDER_SOCKET` and `BACKUP_DIR`, or with `APP_ENV=production` and no `DATA_READ_GID`.
- `BACKUP_DIR` or `OFFSITE_DIR` equal to, inside or containing `DATA_DIR`, or inside `TEMP_ROOT`.

## Compose-only variables (`compose.yaml` interpolation)

These are read by Docker Compose, not by the application. They are placeholders to be
sized for the real VPS.

| Variable | Default | Meaning |
|---|---|---|
| `MEM_LIMIT` | `1g` | Container memory limit. |
| `CPUS` | `1.0` | Container CPU limit. |
| `PIDS_LIMIT` | `64` | Maximum number of processes in the container. |
| `TMPFS_SIZE` | `256m` | Size of the tmpfs mounted at `/app/tmp`. |
| `API_PUBLISH_PORT` | `8081` | Host port (bound to `127.0.0.1`) of the Mini App API, for the owner's HTTPS reverse proxy. |
| `API_MEM_LIMIT`, `API_CPUS` | `512m`, `0.5` | Limits of the `api` container. |
| `STOP_GRACE_PERIOD` | `30s` | Time Compose waits after SIGTERM before SIGKILL. Must exceed `SHUTDOWN_GRACE_SECONDS` + `WORKER_KILL_GRACE_SECONDS` + 5 s. |

## Process exit codes (`python -m image_inspector`)

| Code | Meaning |
|---|---|
| `0` | Normal shutdown, or `--self-check` passed. |
| `2` | Invalid configuration (the error names the variable, never its value). |
| `3` | Temporary storage (`TEMP_ROOT`) unusable. |
| `4` | Database (`DATA_DIR`) unusable. |
| `5` | Workers could not be started. |
| `6` | `--self-check` failed. |
