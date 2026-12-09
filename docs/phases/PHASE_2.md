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
| `storage/db.py` | SQLite (stdlib `sqlite3` on one dedicated thread): settings, daily usage, events, global stats; retention pruning; delete-my-data; WAL mode (required), `secure_delete`, and a `TRUNCATE` checkpoint after every deletion (§8.1). |
| `cli.py` | Entry point: run the bot, or `--self-check` (start workers, process one generated image, stop; never contacts Telegram). `__main__.py` is now a side-effect-free shim. |

### Image flow

1. Private chats only (groups and channels are ignored), allow-list check.
2. `precheck`: document MIME must be `image/*` and not a known-unsupported image type;
   `file_size` must be within `MAX_FILE_SIZE_MB`. **Nothing is downloaded otherwise.**
3. Admission: per-user rate limit, one active job per user, global capacity
   `WORKER_COUNT + QUEUE_MAX_SIZE`, hard cap on tracked users (§8.2).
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
  `0600`. Deletion is file-level, not forensic erasure: what is and is not guaranteed
  under WAL is described in §8.1.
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
- **certifi (MPL-2.0)** is a runtime dependency of aiogram and is outside the
  NFR-LIC-02 list. The owner has explicitly approved it (Phase 2 review); it stays.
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

## 8. Review follow-up (two findings)

The owner approved certifi (MPL-2.0); it stays. Only the two findings below were changed.
No Phase 3 work and no OCR or image analysis were added.

### 8.1 SQLite deletion under WAL

**Finding.** The earlier text said `PRAGMA secure_delete=ON` "overwrites deleted rows".
Under WAL, that is not enough. A test confirmed it before the fix: after delete-my-data,
the main database file held no copy of the user's data, but the `-wal` file still held
older page versions with the `user_key`. A `PASSIVE` checkpoint did not remove them.

**Implementation (`storage/db.py`).**

- WAL is required. `open()` fails with `StorageError` if `journal_mode=WAL` cannot be set.
- `secure_delete=ON` zeroes freed cell space in pages that are written.
- After every deletion, both delete-my-data and retention pruning, the database runs
  `PRAGMA wal_checkpoint(TRUNCATE)`. This copies every frame into the main file and
  truncates the `-wal` to 0 bytes.
- `delete_user` returns `DeletionResult(rows, wal_cleared)`. `prune()` reports
  `wal_cleared` too.
- If another connection holds a read transaction, the checkpoint cannot finish within
  `busy_timeout`. Then `wal_cleared=False` and a warning event `db_wal_checkpoint_pending`
  is logged. The rows are already deleted; only the old page versions in `-wal` remain.
  The hourly maintenance (`prune`) retries the checkpoint. Closing the database (the last
  connection) also checkpoints and removes the WAL. In production the bot is the only
  connection, so this case is not expected, but it is reported if it happens.
  The user is told the truth in this case too (§8.4): they do not get the normal
  "deleted" confirmation.
- Events: `user_data_deleted` and `db_pruned` have a new `wal_cleared` boolean field.
  The new event `db_wal_checkpoint_pending` has no fields.

**What is guaranteed.** After a deletion that reports `wal_cleared=True`, no copy of the
deleted rows can be read from the database file, the `-wal` file or the `-shm` file.
The tests check this with a raw byte search for the `user_key` and the stored values.

**What is not guaranteed.** This is file-level deletion, not forensic erasure. It does not
cover disk blocks freed by the filesystem, filesystem journals, SSD wear-levelling and
remapping, copy-on-write or volume snapshots, or backups (backups are Phase 8).

**Tests (`tests/test_storage.py`):**

| Test | What it shows |
|---|---|
| `test_database_runs_in_wal_mode_with_secure_delete` | `journal_mode=wal`, `secure_delete=1` |
| `test_without_truncate_checkpoint_deleted_rows_survive_in_wal` | negative control: with only a `PASSIVE` checkpoint, the main file is clean but `-wal` still holds the user key |
| `test_delete_my_data_leaves_no_copy_in_database_or_wal` | `DeletionResult(rows=5, wal_cleared=True)`; 0 hits in db, `-wal` and `-shm`; WAL 0 bytes; other users' data intact |
| `test_pruning_leaves_no_copy_in_wal` | the same for retention pruning |
| `test_checkpoint_blocked_by_reader_is_reported_and_retried` | an open reader gives `wal_cleared=False` and the WAL still holds the key; after the reader closes, `checkpoint()` succeeds and every file is clean |
| `test_wal_mode_is_required` | opening fails if WAL cannot be enabled |

### 8.2 Rate-limiter memory bound

**Finding.** `_MAX_TRACKED_USERS` (10,000) only triggered a cleanup. If every tracked user
still had an entry inside the 60 s window, new users were still added, so memory could
grow without bound.

**Implementation (`bot/limits.py`).**

- `MAX_TRACKED_USERS = 10_000` is now a hard cap, configurable per instance through
  `max_tracked_users`. It is not an environment setting.
- Expired entries are dropped on every `try_admit`, using a global arrival-ordered queue.
  This is amortised O(1) and replaces the O(n) scan.
- **Behaviour at capacity:** when the cap is reached and all tracked users are still
  inside the window, a request from a **new** user is rejected with `E_QUEUE_FULL`. The
  user sees the existing Persian "server busy, try again later" message. The bot never
  admits a user it cannot track, because that would bypass the per-user rate limit, so
  this fails closed.
- Users already tracked are not affected: their own rate limit, busy and queue rules
  apply unchanged. Slots free up within 60 s at the latest.
- **Memory bound:** at most `max_tracked_users` users and `max_tracked_users × per_minute`
  timestamps (10,000 × 5 = 50,000 with the defaults), plus the active set, which is
  bounded by `WORKER_COUNT + QUEUE_MAX_SIZE`.

**Tests (`tests/test_limits.py`):** `test_hard_cap_rejects_new_users_while_entries_are_active`
(1,000 new users refused at the cap, no growth; a known user is still admitted; capacity
returns after expiry), `test_cap_counts_users_not_entries`,
`test_rate_limit_still_enforced_at_cap`, `test_memory_stays_bounded_under_many_distinct_users`
(20,000 distinct users, peak exactly 100 tracked users with cap 100), the updated
`test_history_memory_is_bounded`, and `max_tracked_users=0` rejected.

### 8.3 Results (actually executed, 2026-12-08)

| Check | Result |
|---|---|
| `make check` (lock check, ruff, ruff format, mypy strict, pytest with coverage) | **662 passed, 2 skipped**; total coverage 88%. Skipped: the container containment test (no Docker daemon during the host run; it was run separately below) and one temp-file permission test (root bypasses directory permissions). After the doc update, with the daemon running: `pytest` **663 passed, 1 skipped** (only the root permission test) |
| Docker runtime and test images rebuilt | built |
| Test suite inside the test image (`--read-only`, tmpfs `/tmp`) | **597 passed, 2 skipped** (no docker CLI inside the image; chown test needs root) |
| Host container bot-kill test (`II_TEST_IMAGE=image-inspector:phase2-test`) | **2 passed**; container exited after 0.135 s, worker, helper and tracker gone after 0.155 s |
| Hardened runtime self-check (read-only, `--init`, `cap-drop ALL`, `no-new-privileges`, `pids-limit 64`, tmpfs, data volume, fake test values) | exit 0, `self_check_passed`; `db_pruned` logged `wal_cleared: true` on the volume |
| `docker compose config --quiet` | OK |

**Remaining limitations of these fixes:**

- Forensic erasure is out of scope (see 8.1).
- A blocked checkpoint is retried hourly, not immediately.
- At the tracked-user cap, new users get "server busy" for up to 60 s. This is a
  deliberate trade-off: under a flood of distinct new users, availability for new users
  is limited instead of rate limiting or memory. Like all limiter state, it resets on
  restart.
- No real Telegram traffic, as in §7.

### 8.4 Follow-up: delete-my-data reply when the WAL cleanup is pending

**Change (`bot/handlers.py`, `bot/messages_fa.py`).** `delete_user()` can report
`wal_cleared=False`. In that case the user no longer gets the normal complete-deletion
confirmation (`fa.DELETED`). They get `fa.DELETED_WAL_PENDING` instead, both as the
callback answer and as the edited message:

> ✅ رکوردهای شما از پایگاه داده حذف شد. پاک‌سازی نسخه‌های قدیمی در فایل WAL پایگاه داده
> هنوز انجام نشده است و به‌طور خودکار دوباره تلاش می‌شود.

(In English: your records have been deleted from the database; cleanup of old copies in
the database WAL file is not done yet and will be retried automatically.) The text is 141
characters, within Telegram's 200-character callback-answer limit. ZWNJ is written as
`chr(0x200C)` in source. With `wal_cleared=True`, the reply is `fa.DELETED`, as before.
Logging is unchanged: `user_data_deleted` with the boolean `wal_cleared`, plus
`db_wal_checkpoint_pending` with no fields. Neither event carries any user identifier.
The SQLite and rate-limiter code were not changed.

**Tests (`tests/test_bot.py`):**

- `test_delete_my_data_wal_cleared_confirms_complete_deletion`: `fa.DELETED` in the
  answer and the edit, never the pending text; the log has `wal_cleared: true` and no
  pending event.
- `test_delete_my_data_wal_pending_is_not_reported_as_complete`: `Database.checkpoint`
  is monkeypatched to return `False`. The answer and the edit are
  `fa.DELETED_WAL_PENDING`, never `fa.DELETED`; the rows are still deleted; the log has
  `wal_cleared: false` and `db_wal_checkpoint_pending`.
- In both tests, the log never contains the raw user ID, the `user_key` or the token.
- `test_wal_pending_message_fits_a_callback_answer` checks the 200-character limit.
- The existing `test_delete_my_data_with_confirmation` also checks the callback answer.

The pending case in the handler test is **simulated** (monkeypatch). A real checkpoint
blocked by a reader is tested at storage level
(`test_checkpoint_blocked_by_reader_is_reported_and_retried`, §8.1).

**Results (executed 2026-12-08):**

| Check | Result |
|---|---|
| `make check` (lock, ruff, format, mypy strict, pytest with coverage) | **666 passed, 1 skipped** (root bypasses directory permissions); the Docker daemon was running, so the container containment test ran and passed; coverage 88% |
| Test image rebuilt; suite inside it (read-only, tmpfs `/tmp`) | **600 passed, 2 skipped** (no docker CLI in the image; chown test needs root) |

The runtime image and the self-check were not re-run for this change, which touches only
the reply text. No real Telegram traffic was used (§7).
