# Phase P8 — Processing queue, reliability, idempotency and cost controls

Status: **implemented, not accepted.** Started under the owner's recorded waiver of gate
rule 1 (`PHASE_7.md` §5). The P7 manual acceptance and Closure C remain open. Nothing was
deployed.

Specification: `DELIVERY_PLAN.md` P8; `CATEGORIZATION_PLAN.md` §19 (queue), §20 (limits),
§9 (usage and cost), decisions D13–D15.

## 1. Implementation plan

1. Queue primitives without I/O: fair scheduler, retry policy and breaker, usage limits,
   keyed hashes (`image_inspector/queue/`).
2. Provider client: retry classes, `Retry-After`, breaker, pacing, per-pass deadline,
   stop flag for cancellation.
3. Storage: migration `0003`, job stages, source and content keys, recovery.
4. Bot: queued job pipeline with a per-image status message, cancel and re-analyse
   buttons, duplicate handling, limits and warnings; start-up recovery.
5. Configuration, tests, documentation.

## 2. Specification conflicts and decisions

| Item | Plan says | Done | Why |
|---|---|---|---|
| Identical bytes from a new message | "prompt, no request until confirmed" | The stored result is shown at once, marked as a reused result with no request and no charge, with a **Re-analyse** button (a new, charged job) | The prompt and the reused result are one message; the user still confirms any new request explicitly (D14). |
| Persisting the last `update_id` | Planned in the P8 design notes | Not implemented | The keyed source hash in `job_sources` (unique, written in the job-creating transaction) already makes a redelivered update a no-op, also after a restart. |
| Telegram reply after restart | — | Recovered jobs run, but cannot reply in Telegram | No chat ID is stored (privacy design). Results are stored and will appear in the history (P13). |
| Jobs in `received`/`validating` at a crash | "queued jobs resume" | Lost; the user must resend | No `file_id` or temporary file is kept by design. Only stored (`queued`) jobs can resume. |
| Duplicate reuse without storage | — | Unavailable; only in-memory source dedupe | Needs stored results. |
| Album handling | "album of several images" | Each image of an album is its own Telegram message and therefore its own job | aiogram delivers album items as separate messages. |

## 3. What was built

### 3.1 Components

- `image_inspector/queue/scheduler.py` — `FairScheduler`: admission against global and
  per-user capacity, round-robin grant of provider slots with per-user concurrency,
  position estimate, cancellation (queued → no request; in flight → marked, the result is
  still recorded and no further attempts are made), content-free metrics.
- `image_inspector/queue/resilience.py` — `RetryPolicy` (jittered exponential backoff,
  per-pass deadline), `CircuitBreaker` (persistable state), `RequestPacer` (requests wait,
  they are not refused), `parse_retry_after` (seconds or HTTP date, capped at 300 s).
- `image_inspector/queue/usage_limits.py` — daily and monthly request-job limits, optional
  per-user and global cost ceilings, worst-case reservations, fail-closed without pricing,
  80 % warnings.
- `image_inspector/queue/idempotency.py` — keyed source hash and per-user content HMAC,
  each under its own sub-key derived from `PSEUDONYM_KEY`; bounded in-memory source set.
- `image_inspector/vision/client.py` — retry classes:

  | Class | Cases | Retried |
  |---|---|---|
  | `before_send` | connection failed before sending | yes |
  | `rate_limited` | 429 (honours `Retry-After`) | yes |
  | `server` | 500, 502, 503; 200 with `aborted` / `insufficient_system_resource` | yes |
  | `uncertain` | read timeout or broken connection after sending; 504; 408 | **never** |
  | `permanent` | everything else | never |

- `image_inspector/bot/handlers.py` — the job pipeline: source dedupe → pre-check →
  rate limit → maintenance and quota → limit check → admission → download and worker
  validation → content hash → duplicate reuse or store → wait for a provider slot (queue
  position shown) → limit re-check and reservation → request → result or failure, usage
  recorded → reservation settled. Cancel and re-analyse buttons; start-up recovery.
- `image_inspector/bot/app.py` — builds the scheduler, limits, keyed hashes and the shared
  reliability objects from settings; loads and saves the breaker state; recovers jobs at
  start; closes the queue at shutdown.

### 3.2 Database migration

`0003_queue_limits.sql` (versioned, forward-only):

- `user_daily_usage` and `global_daily_stats`: `requests`, `cost_reserved_micro`.
- `processing_jobs`: `content_hmac`, `reused_from`; index on `stage`; partial index on
  `images (user_key, content_hmac)`.

`job_sources` and `queue_state` were created in P7 and are used now.

### 3.3 New user-visible texts (Persian)

Cancel and re-analyse buttons, queue position, cancel outcomes (queued / in flight / not
possible), the "cancelled — result of the request already sent" header, duplicate reuse,
waiting for an identical image in progress, limit and ceiling refusals, 80 % warnings. No
provider name appears; numbers use ASCII digits.

## 4. Tests and evidence

### 4.1 Gate

`make check` (lock check, ruff, ruff format, mypy strict, pytest with coverage): see §4.4.

### 4.2 Plan tests

| Plan test | Where |
|---|---|
| Fairness: one user with 100 jobs cannot starve another | `test_queue.py::test_fairness_heavy_user_does_not_starve_another`, `test_round_robin_three_users` |
| Limits and capacities from environment variables | `test_bot.py::test_bounded_queue_per_user_and_global`, `test_provider_queue_shows_position`, `test_config.py` |
| Back-pressure messages | `test_bot.py::test_bounded_queue_per_user_and_global` |
| Every retry class; no retry for permanent failures; `Retry-After` | `test_vision.py` (429, 503, 504, timeout, client errors, attempts), `test_queue.py::test_retry_after_parsing` |
| Circuit breaker | `test_queue.py::test_circuit_breaker_opens_and_recovers` |
| Duplicate update → one job | `test_bot_storage.py::test_redelivered_update_creates_one_job` (also after a restart) |
| Two simultaneous duplicates → one job | `test_bot_storage.py::test_two_simultaneous_duplicates_make_one_request` |
| Identical bytes → reuse, no request until confirmed | `test_bot_storage.py::test_identical_bytes_reuse_previous_result_without_request` |
| Cancel queued (no request) and in flight (no further request, result recorded) | `test_queue.py::test_cancel_queued_makes_no_request`, `test_cancel_before_acquire`, `test_bot_storage.py::test_cancel_in_flight_keeps_result` |
| Every provider call has a usage row | `test_vision.py` (attempts per call); recording via `StorageBridge` (P7 tests) |
| Limits and ceilings with a fake clock | `test_queue.py::test_daily_limit_with_reservations`, `test_monthly_limit_and_new_day`, `test_cost_ceilings_and_fail_closed` |
| Adversarial corpus rejected by the worker | Existing `test_validation.py`, `test_failure_cases.py`, `test_containment.py` (bombs, truncated, huge dimensions, CMYK, animated, polyglots; unchanged in P8) |
| Crash recovery: queued resume; sent → `interrupted`, not re-sent | `test_bot_storage.py::test_crash_recovery_never_resends_interrupted` |

### 4.3 Load test

`test_queue.py::test_load_1000_jobs_bounded`: 1,000 jobs from 10 users through the
scheduler with a fake provider; peak provider concurrency never above the limit (2); all
internal structures empty afterwards (no growth). Hardware: the development container of
this session (shared cloud vCPU). It is a scheduler-level test with an in-process fake
provider; it does not measure network latency, the real provider or the VPS.

### 4.4 Results

`make check` on 2026-12-10 (this development container): lock check, ruff, ruff format
and mypy strict clean; **965 passed, 2 skipped** (the same two environment skips as P7:
container-runtime containment); total line coverage 74 %. No dependency was added, so the
P7 `pip-audit` result stands.

## 5. Limitations and open items

- Not accepted: owner manual acceptance (album, duplicates, cancel, a low test limit,
  warnings) is pending; see `docs/OWNER_RUNBOOK_FA.md`.
- Kill-the-bot-in-each-stage tests use the recovery function against seeded job stages,
  not real process kills at each stage; real process restarts are part of final debugging.
- Completed records unchanged across recovery is covered by `recover_jobs` only touching
  open stages (SQL `WHERE stage …`); a checksum-before-and-after test is not separate.
- Queue health metrics exist (`FairScheduler.metrics()`), but no exporter; monitoring is
  a later deployment concern.
- Duplicate reuse shows the earlier job's cost lines alongside a "no new cost" header.
