# Phase 2 — Telegram Bot Core: Implementation Notes

Status: implemented (2026-12-08). Awaiting owner review. Phase 3 has **not** been started.

Phase 2 adds the Telegram bot (aiogram 3), safe image intake and validation, the worker
supervisor with process containment, SQLite storage for settings and pseudonymous
counters, and the error boundary. Workers run a **stub pipeline** that decodes and
sanitises the image and returns basic metadata (format, dimensions, orientation,
metadata-stripped flag). There is **no OCR, no quality analysis, no classification and no
report generation**: those are Phases 3–6. No VPS was touched, nothing was deployed, and
no paid API or external AI service is used.

## 1. What is implemented

| Module | Purpose |
|---|---|
| `bot/app.py` | Lifecycle: temp root → database (+ pruning) → workers → long polling; hourly maintenance (pruning, stale sweep that skips live dirs); graceful shutdown. |
| `bot/handlers.py` | Routers for `/start`, `/help`, `/settings` (inline keyboard, delete-my-data with confirmation), `/stats` (own counters; admins also see global counters), photos, image documents, everything else. Middlewares: correlation ID + error boundary, access control. The image flow with status feedback and guaranteed cleanup. |
| `bot/intake.py` | Pre-checks before download (`file_size`, MIME pre-filter), capped streamed download into `jobs/<id>/in.bin`, content sniffing. |
| `bot/limits.py` | Per-user sliding-window rate limit, one active job per user, bounded queue with queue position. In memory, keyed by `user_key`. |
| `bot/messages_fa.py` | Every user-facing Persian text (ASCII digits; ZWNJ via `chr(0x200C)`, never literal). |
| `security/validation.py` | Magic-byte sniffing (JPEG, PNG, WEBP, BMP, TIFF), pixel limit from the header before decoding, minimum side, first frame only, `exif_transpose`, alpha flattening, and a brand-new RGB image without any metadata. |
| `workers/supervisor.py` | `WorkerSupervisor` (ARCHITECTURE §11.2): `spawn` workers, deadlines, RSS cap per process group, crash detection, termination sequence, confirmed death before cleanup and replacement, `D`-state handling, recycling, shutdown. |
| `workers/worker_main.py` | Race-safe worker start-up: `PR_SET_PDEATHSIG` → `getppid()` check → `setsid()` → PGID record → thread caps/`TMPDIR` → pipeline load → `READY`. |
| `workers/helpers.py` | The only module that starts subprocesses: allow-list, timeout, exec launcher with its own race-safe parent-death check (§11.3, L2). The production allow-list is **empty** in Phase 2. |
| `workers/protocol.py` | JSON messages (never pickle) with strict validation. |
| `workers/recovery.py` | Startup recovery sweep of stale worker groups (L4, recovery only). |
| `workers/procutil.py` | `/proc` reading with PID start times, safe group signalling. |
| `pipeline/stub.py` | The Phase 2 stub pipeline. |
| `storage/db.py` | SQLite (stdlib `sqlite3` on one dedicated thread): settings, daily usage, events, global stats; retention pruning; delete-my-data; `secure_delete`. |
| `cli.py` | Entry point: run the bot, or `--self-check` (start workers, process one generated image, stop; never contacts Telegram). `__main__.py` is now a side-effect-free shim. |

### Image flow

1. Private chats only (groups and channels are ignored), allow-list check.
2. `precheck`: document MIME must be `image/*` and not a known-unsupported image type;
   `file_size` must be within `MAX_FILE_SIZE_MB`. **Nothing is downloaded otherwise.**
3. Admission: per-user rate limit, one active job per user, global capacity
   `WORKER_COUNT + QUEUE_MAX_SIZE`.
4. Status message "در حال دریافت…", `typing` chat action; for compressed photos, a hint to
   send the image as a file (FR-BOT-06).
5. `getFile` (size re-checked), streamed download with a byte cap and a deadline into a
   server-named file; the format is decided by magic bytes.
6. Status edited to "در حال پردازش…" or the queue position. The job dir is handed to the
   supervisor, which deletes it once the worker has answered or is confirmed dead.
7. Result or Persian error message; the counters are recorded.

The job dir is removed on success, rejection, download failure, unexpected error and
cancellation (`finally` block; ownership is tracked explicitly).

## 2. Privacy and logging

- Fail-closed logging from Phase 1 is unchanged. All new events are declared with
  schemas: no free-text fields, no raw Telegram IDs, no filenames, captions, message
  text, file IDs or URLs. aiogram's exception class names are an explicit `EnumField`.
- The Bot API download URL contains the token. It is built only inside `intake.py`, is
  never logged, and download errors are replaced by a fixed error code.
- The startup event logs `allowed_user_count`, `admin_user_count` and `access_mode`, never
  the IDs.
- SQLite stores only `user_key` (HMAC), settings, days, timestamps, durations, statuses
  and error codes. `events` has no image class. The database directory is `0700`, the file
  `0600`, and `PRAGMA secure_delete=ON` overwrites deleted rows.
- Tests check that a caption, a filename, a message text, a raw user ID, an exception
  message, the token and the file URL never reach the log output
  (`test_logs_never_contain_user_content_or_ids`).

## 3. Worker containment

Termination bound **`T_KILL` = 5 s** (ACCEPTANCE_CRITERIA). Liveness is checked through
`/proc` against PID start times. Layers (ARCHITECTURE §11.3):

| Layer | Mechanism | Tested by |
|---|---|---|
| L1 | Supervisor termination sequence on the worker's process group | `tests/test_supervisor.py` |
| L2 | `PR_SET_PDEATHSIG=SIGKILL` in workers and in the helper exec launcher, each followed by a parent check | `tests/test_containment.py` (harness acting as subreaper) |
| L3 | Container `init` + private PID namespace | `tests/test_container_containment.py` (host-side, needs Docker) |
| L4 | Startup recovery sweep (recovery only, never counted as containment) | `tests/test_containment.py` |

`D` state is **simulated** (the process-state reading is injected), as the acceptance
criteria require. No real process was put into `D` state.

Python's `multiprocessing` `spawn` context starts a **resource tracker** process, a child
of the bot outside the worker group. It exits on EOF when the bot dies. The bot-kill tests
also watch it.

## 4. Results actually obtained (2026-12-08, development sandbox)

Environment: Linux x86_64, Python 3.12.3, 4 CPUs (sandbox; **not** the target VPS).

| Check | Command | Result |
|---|---|---|
| Lock files | `make lock-check` | in sync |
| Lint + format | `make lint` | all checks passed; 67 files formatted |
| Types | `make typecheck` (mypy strict) | no issues in 55 source files |
| Tests (local, as root) | `make test` | **652 passed, 1 skipped** (`root bypasses directory permissions`), branch coverage 88% |
| Docker build | `docker build --target runtime` / `--target test` | both succeeded (`image-inspector:phase2`, `:phase2-test`) |
| Tests in container | `docker run --rm --read-only --tmpfs /tmp:rw,size=256m image-inspector:phase2-test -q -rs` | **586 passed, 2 skipped** as uid 10001 on a read-only rootfs. Skips: `needs root to chown to another uid`, and the host-side container test (`docker CLI not installed` inside the container). Repository-hygiene tests are excluded from the image by `.dockerignore`, as in Phase 1. |
| Container bot-kill (host) | `II_TEST_IMAGE=image-inspector:phase2-test pytest tests/test_container_containment.py` | passed in every run during development: container exited 0.12–0.15 s after the bot's `SIGKILL`; worker, helper and resource tracker gone after 0.14–0.17 s |
| Runtime self-check | hardened `docker run` (read-only, `--init`, `cap-drop ALL`, `no-new-privileges`, `pids-limit 64`, tmpfs, data volume) `image-inspector:phase2 --self-check` | exit 0, `self_check_passed`; the image runs as `uid=10001(app)` |
| Compose | `docker compose config --quiet` | valid (Docker Compose v5.7.1) |

The Docker daemon was **not running** in the sandbox at first. It was started manually
(`dockerd`, Docker 29.9.3, cgroup v1). The fake test token and key were used; no real
credentials exist in this environment.

Containment timings from the harness (`tests/support/containment_harness.py`, without a
container), typical runs:

| Scenario | Result |
|---|---|
| Parent-death race (worker delayed 1.5 s before `prctl`, bot exits during the delay) | worker exits with code 75 (`EXIT_ORPHANED`), no PGID record written (it stopped before loading the pipeline) |
| Helper launcher race (launcher delayed before `prctl`, worker exits) | launcher exits with code 71, the helper binary never ran (marker file absent) |
| Bot `SIGKILL` while a job runs a `sleep` helper | worker and helper gone after ≈ 0.005 s; resource tracker after ≈ 0.011 s; no survivors |
| Worker-only `SIGKILL` with helper | helper gone after ≈ 0.006 s; the supervisor found the group empty before spawning the replacement |
| Job blocked in native code, ignoring `SIGTERM` (timeout 1 s) | outcome `timeout`; worker dead; elapsed < timeout + grace + `T_KILL` |

All these numbers come from a shared sandbox and are **not** VPS measurements.

### Correction made during this phase

The first version of the harness reported the resource tracker as a survivor. The cause
was the harness itself: after reformatting, its polling loop no longer included the
tracker, so the tracker was checked only once, about 5 ms after the kill, before it had
exited. With the loop fixed, the tracker is gone after ≈ 11 ms in every run. The tracker
was never claimed as a containment result before the fix.

A real defect was also found and fixed while documenting: the hourly stale sweep would
have deleted the scratch dirs of long-lived workers (older than
`STALE_DIR_MAX_AGE_SECONDS`) and the dirs of jobs still waiting in the queue. The sweep
now skips `WorkerSupervisor.active_paths()` and the handlers' active job dirs
(`test_periodic_sweep_never_removes_live_worker_or_job_dirs`).

## 5. Acceptance criteria (Phase 2) — status

| Criterion | Status |
|---|---|
| `/start`, `/help`, `/settings`, `/stats` in Persian (mocked Telegram) | tested (`tests/test_bot.py`) |
| Settings persist in SQLite and survive a restart | tested (`test_settings_default_and_persist_across_restart`) |
| Photos and image documents accepted; non-images rejected politely | tested |
| Oversized files rejected before download (`file_size`) | tested (no `getFile`, no download); download cap also tested |
| Invalid, corrupt, decompression-bomb files → correct Persian message | tested through **real workers** (`test_fixtures_through_real_workers`) and in `tests/test_validation.py` |
| EXIF orientation applied, metadata (incl. GPS) stripped | tested with a generated fixture carrying orientation and GPS |
| Rate limit, single active job, bounded queue with overflow message | tested |
| Worker supervision items (spawn, own group, native-block timeout with helper, cleanup, replacement after confirmed death, concurrent job unaffected, crash, RSS cap) | tested (`tests/test_supervisor.py`) |
| Parent-death race, helper launcher race, bot-kill without container, worker-crash with helper | tested (`tests/test_containment.py`) |
| Bot-kill in the container | tested from the host (`tests/test_container_containment.py`); needs Docker and the built image, otherwise skipped with the reason |
| Helpers in the worker's group; source scan (no subprocess outside `helpers.py`; no `start_new_session`/`process_group`/`preexec_fn`/`shell=True`) | tested |
| Startup sweep (matching group killed, reused PGID ignored) | tested; recovery only |
| `D`-state supervisor behaviour (simulated) | tested |
| Graceful shutdown leaves no workers/helpers and empty temp dirs | tested at supervisor level and by the self-check |
| Temp root empty after N success/failure/timeout/crash jobs | tested |
| Storage privacy schema test | tested (exact column allow-list per table) |
| Retention pruning (fake clock) and delete-my-data | tested |
| No stack traces to users; correlation ID on errors | tested |

## 6. Deviations from the Phase 0 plan

- **Storage driver:** stdlib `sqlite3` on a dedicated single thread instead of `aiosqlite`
  (TD-07). This avoids a dependency, and the event loop never blocks on the database. One
  `storage/db.py` instead of `db.py`/`repo.py`/`retention.py`.
- **Module layout:** `bot/handlers.py` (all routers and both middlewares) instead of
  `routers/` and `middlewares.py`; `bot/limits.py` instead of `queue.py` (waiting jobs
  queue on the supervisor's FIFO waiters); `bot/intake.py` added. Additions in `workers/`:
  `procutil.py`, `recovery.py`. The stub is `pipeline/stub.py`. The entry point moved to
  `cli.py`; `__main__.py` is a side-effect-free shim because `spawn` re-imports it in
  every worker.
- **Phase 1 placeholder event** `foundation_ready` is gone. `python -m image_inspector` now
  runs the bot; `--self-check` replaces the placeholder behaviour for smoke tests.
- **Rate limiter and queue state are in memory.** They reset on restart. Nothing about
  them is persisted.
- **`/stats` for admins** shows global images, errors, average time, days and the number
  of users with stored settings (a count, no identifiers).

## 7. Not tested / known limitations

- **No real Telegram traffic.** No bot token exists in this environment and no message was
  sent to Telegram. All bot behaviour was tested with a fake aiogram session
  (`tests/support/fake_telegram.py`). Long polling (`run_bot`), real `getFile`/download
  against Telegram, signal handling by aiogram's polling loop and the full SIGTERM
  shutdown of a running bot were **not** exercised end to end. Their components
  (`stop_services`, supervisor shutdown, database close, temp purge) are tested,
  including by `--self-check`.
- **Persian wording** was written by the implementer and has **not** been reviewed by a
  native speaker or by the owner.
- **Coverage figures** do not include code that runs only in spawned processes
  (`worker_main.py`, `helpers.py`, `pipeline/stub.py` show low or 0% line coverage). Their
  behaviour is covered by the supervisor and containment tests, which run them as real
  processes.
- **`D` state** is simulated only, by design (ACCEPTANCE_CRITERIA).
- **Linux only.** Workers rely on `prctl` and `/proc`. On other platforms the
  supervisor and containment tests are skipped with "not supported".
- **Albums (FR-BOT-15, "could")** are not handled specially: each image of an album is
  a separate message, so with one active job per user the second and later images get
  the "previous image still processing" message.
- **certifi (MPL-2.0)** is a new runtime dependency of aiogram and is outside the
  NFR-LIC-02 list. It needs the owner's explicit acceptance (THIRD_PARTY_LICENSES.md).
- **Pillow-bundled native libraries:** licences were taken from Pillow's bundled LICENSE
  file. Whether the libavif contributor components listed there are compiled into the
  wheel was not verified (AVIF is never decoded: formats are restricted).
- **Defaults are placeholders**, not measurements: `WORKER_RSS_LIMIT_MB=1536`,
  `WORKER_COUNT=1`, timeouts, tmpfs size, memory and PID limits. Phase 7 measures them.
- The download is written to the tmpfs with synchronous writes of up to 64 KiB per chunk
  from the event loop.
- Compose keeps `restart: "no"`; a production restart policy and deployment are Phase 8.
- The helper allow-list is empty in production. Helper containment was tested with
  `/bin/sleep` and `/usr/bin/touch` stand-ins. Phase 3 repeats these tests with any real
  helper (for example Tesseract), as ACCEPTANCE_CRITERIA requires.
