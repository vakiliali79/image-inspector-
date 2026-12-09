# Image Inspector — Delivery Plan, Phases P7–P15

Status: **planning document, 2026-12-09. No phase has started.** Branch
`ccr-e53f2e54-nn9xuh`.

This is the **single authoritative definition** of the phases after Phase 6: their scope,
exclusions, dependencies, security and privacy implications, database, API and UI changes,
tests, documentation and exit criteria. Policies are defined once in
[`CATEGORIZATION_PLAN.md`](CATEGORIZATION_PLAN.md) (the architecture plan, cited below as
"Plan §n"); this document assigns them to phases and does not restate them. The phase order
is decision D8, **approved on 2026-12-09**.

## Gate rules (apply to every phase)

1. Phases run strictly in order. A phase starts only after the previous one has been
   reviewed and **accepted by the owner in writing**, and the owner has **explicitly
   approved** the next one.
2. Each phase is committed separately on the development branch, with `docs/phases/PHASE_N.md`
   containing the real output of every test that was run, and every skipped test or
   environment limit stated.
3. No phase is marked complete without that evidence. A test is reported as passed only if
   it was executed.
4. The full gate is green at the end of each phase: dependency lock check, `ruff`, `mypy`
   (strict), `pytest` with coverage, self-check.
5. Every phase keeps the standing rules: no secrets in commits or logs; logs contain declared
   content-free events only; no GPL/AGPL runtime dependencies; the provider name never appears
   in user-facing text («پردازشگر تصویر»); financial safety (Plan §13); raw extraction
   immutability (Plan §3.3).
6. No deployment, VPS, DNS, TLS, port or production change before P15, and P15 needs its own
   authorisation.
7. A **threat-model update** (`docs/THREAT_MODEL.md`, created in P7) and a **security
   checklist** are part of every phase's documentation.
8. Any new dependency gets a licence review and a pinned hash in the same phase.

## Summary

| Phase | Name | Depends on | Main approved capabilities |
|---|---|---|---|
| C | Closure of the DeepSeek migration | — | Q12 |
| P7 | Secure storage, encryption and the deletion lifecycle | C | D2, D6, Q2, Q3 (storage), Q5, Q6, Q8 |
| P8 | Processing queue, reliability, idempotency and cost controls | P7 | B, D, E |
| P9 | Pass 2: contextual correction, structured extraction, categorization; provider abstraction | P8 | D1, Q1, Q3, Q4 |
| P10 | Manual editing, review and audit trail | P9 | C |
| P11 | Mini App backend API and authentication | P10 | D4, Q10, Q11 |
| P12 | Data export | P11 | A |
| P13 | Mini App frontend | P12 | D3, Q7, Mini App quality requirements |
| P14 | Integration, hardening, performance, security review, disaster-recovery drills | P13 | engineering requirements |
| P15 | Production deployment (separate authorisation) | P14 | D5 |

Why this order: storage must exist before a persistent queue (jobs reference stored
originals, never Telegram file IDs); queue, idempotency and cost controls must exist before
pass 2 doubles the number of paid requests; editing needs pass-2 records; the API exposes
finished domain services; export needs the API's authorization and download route; the
frontend needs every API including export; integration and hardening precede deployment.

## Engineering requirements by phase

| Requirement | Phase(s) |
|---|---|
| Threat modelling and security review | model created P7, updated every phase; consolidated review P14 |
| File content validation, MIME verification, size limits | existing (Phase 2); re-verified and extended P8; API uploads none (the API accepts no image uploads); export size caps P12 |
| Malformed images and decompression bombs | existing worker limits; adversarial corpus tests P8; re-run P14 |
| Rate limiting and abuse prevention | bot P8; API P11; export P12; load tests P14 |
| API authorization and IDOR testing | P11 (all routes), P12 (export), P14 (consolidated suite) |
| Database migration and rollback/recovery strategy | P7 (strategy, runner, pre-migration backup); every later schema change |
| Automated security tests | every phase; `ruff` security rules and `pip-audit` (Apache-2.0, dev only) added P7 |
| Performance and load tests | queue P8; API P11; frontend P13; full P14 |
| Queue and worker failure tests | P8; re-run P14 |
| Backup and restore drills | local P7; full drill P14; production P15 and quarterly |
| Health checks and monitoring | queue health P8; API health P11; production monitoring P15 |
| Structured, privacy-safe logging | every phase (declared events only) |
| Disaster recovery documentation | data and keys P7; complete runbook P14; production P15 |
| Development, test and production separation | P7 (config profiles, production refuses test keys and vice versa); P15 (production) |
| Dependency pinning, licence review, security updates | P7 (documented process); every phase for new dependencies |
| Modular provider architecture | P9 (Plan §23) |
| Accessibility, responsive layout, Telegram Android/iOS, Persian RTL | P13 (automated + owner manual); P14 (verification) |

---

## C — Closure of the DeepSeek migration

- **Scope:** record the owner's real Telegram test against `DEEPSEEK_MIGRATION.md` §8 and
  the owner's acceptance statement. Phase 6 is already recorded as superseded (Q12).
- **Exclusions:** no code change unless the test finds a defect (then a separate,
  approved fix).
- **Dependencies:** the owner deploys the current branch (outside this plan's authority).
- **Security and privacy:** the test record holds no image content or financial values.
- **Database/API/UI:** none.
- **Automated tests:** the existing gate, re-run on the deployed commit.
- **Manual acceptance:** the owner's Telegram test (receipt, card, other image; error case).
- **Failure tests:** one deliberately unsupported file and one oversized file.
- **Documentation:** `DEEPSEEK_MIGRATION.md` §8 completed.
- **Exit criteria:** checklist complete and signed by the owner, or an explicit written waiver.

## P7 — Secure storage, encryption and the deletion lifecycle

- **Scope:**
  - threat model v1 (`docs/THREAT_MODEL.md`): assets, actors, trust boundaries, abuse cases;
  - schema and forward-only migrations for Plan §10 (all tables, including those first
    filled in later phases); migration runner; automatic pre-migration backup;
  - encryption and key hierarchy (Plan §7.2); the `KeyManager` adapter for the external KMS
    with a development/test emulator (production refuses the emulator); daily epoch roll with
    per-user re-keying, pre-provisioning of the next 5 epochs with destruction times fixed
    at version creation, 30-day master-key rotation tooling (Plan §7.3);
  - the key-holder process (Plan §7.3): sole holder of plaintext epoch keys and of the KMS
    credential, peer-checked local socket, no export operation, core dumps disabled and
    non-dumpable, daily in-memory hand-over, hard lifetime limits with watchdogs; bot and API
    key caches with TTL and daily process recycling; the API never receives an epoch key;
  - the four-phase daily roll of Plan §7.3 (re-wrap in one transaction, key-holder
    confirmation of the committed epoch state through a read-only connection before the
    previous epoch key is retired, hand-over by committed state, invariant and repair
    check), and restores that re-key only after tombstones (Plan §8.6);
  - encrypted blob store: exact original bytes with metadata, stripped prepared image and
    thumbnail (Plan §7.1);
  - persistence of every processed image, pass-1 text stored **exactly as received** (the
    current `strip()` moves to the presentation layer), pass-1 usage per attempt, technical
    failures;
  - Recently Deleted, purge sequence, deletion ledger, start-up replay, restore staging tool,
    backups with `VACUUM INTO` to a local backup volume and an encrypted off-site target
    (tested locally with a stand-in target), the exact schedule of Plan §8.5 (sets deleted
    and expired off-site at 6 days, KMS destruction starting at 6 days and complete by
    7 days including the 24-hour maximum delay), backup inventory and verifier including KMS
    destruction-state checks, failure handling F1–F10 (Plan §8.9);
  - pricing versions and cost estimate for pass 1 (Plan §9); per-pass usage line in Telegram
    (Q4) for pass 1;
  - storage quota (Plan §7.5); aggregates and their retention (Plan §8.8);
  - environment profiles (development, test, production) with separate keys and data
    directories; production refuses test keys and test refuses production keys;
  - dependency and licence process documented; `cryptography` added with licence review.
- **Exclusions:** queue changes, pass 2, editing, API, export, frontend, deployment.
- **Dependencies:** closure step C.
- **Security and privacy:** first stored content; privacy texts change in the same commit
  that enables storage (Plan §16); new secret: the least-privilege KMS credential (the master
  key itself never leaves the KMS).
- **Database:** all Plan §10 tables, triggers, composite foreign keys. **API/UI:** none
  (bot `/help` and delete confirmations updated; Persian quota and storage-failure messages).
- **Automated tests:**
  - migrations from a database created by the current code, existing data preserved,
    re-run is a no-op; rollback by restoring the pre-migration backup;
  - foreign keys enforced; cross-user references rejected; immutability triggers;
  - encryption: AAD binding, tamper and wrong-key failures; plaintext markers never present in
    database, WAL, blobs, backups or logs;
  - raw-text immutability with whitespace, bidi, zero-width, HTML and digit-variant cases;
  - original bytes round-trip with EXIF GPS and device tags; derivatives stripped; metadata
    never in columns, logs or output;
  - isolation: user B cannot list, count, read, search, delete, restore or purge user A's
    items (including a property test with random IDs);
  - all deletion tests of Plan §8.7 (G1, crash per purge step, restore cannot resurrect,
    missing/broken/truncated/forged ledger, backup expiry in both locations and verifier,
    epoch roll and version destruction making pre-purge residue undecryptable by
    `S_e + 7 days` ≤ T + 7 days, with the emulator's destruction delay set to the 24-hour
    maximum, independently of the 30-day rotation);
  - quota, aggregates, pricing and unknown-usage handling; log scans; environment-profile
    refusal tests;
  - the key-availability acceptance criteria AC-K1–AC-K11 of Plan §8.7 (KMS outage, process
    restart, server restart, expired key material, attempted recovery after key destruction,
    extraction protection, interrupted re-wrapping, partial database update, key-holder
    hand-over failure, restoring backups from each retained epoch from the local and the
    off-site copy, persistent roll failure), with real processes, the emulator and a fake
    clock;
  - every failure case of Plan §8.9 with the emulator and a fake clock: KMS unreachable while
    the key holder runs (rolls continue from the in-memory pool; alerts); key-holder or
    server restart during the outage (maintenance; destruction on schedule); failed
    hand-over; expired key material refused; pool exhausted (stored data protected by
    the last version becomes unreadable at its fixed time; the deadline is never extended);
    service stopped through a destruction time (deadline still met); restart without the KMS
    (maintenance, no new images; destruction still on schedule); off-site target unreachable
    (lifecycle expiry); a KMS that fails to destroy (verifier alert, repeated requests).
- **Manual acceptance:** the owner sends images in a test bot (test profile), checks
  `/help`, deletes one image, restores it, purges it, runs delete-all, and runs the restore
  tool on a backup made before a deletion.
- **Failure and recovery tests:** kill the bot during persistence and during each purge step;
  corrupt a blob; remove a ledger copy; fill the quota; start with a missing or wrong key;
  kill the key holder with and without the KMS reachable.
- **Documentation:** `PHASE_7.md`, `THREAT_MODEL.md`, KMS requirements and key-management,
  backup and restore procedures (draft `OPERATIONS.md` sections), migration and rollback strategy, privacy
  texts, updates to ARCHITECTURE §5.2, REQUIREMENTS, PROJECT_VISION, README.
- **Exit criteria:** every automated test above passes and is recorded, including AC-K1–AC-K11;
  the owner's manual checks are recorded; no plaintext and no key material found by the
  scans; the full gate is green; no deployment.

## P8 — Processing queue, reliability, idempotency and cost controls

- **Scope:** Plan §19 and §20 for pass 1:
  - persistent queue with stages, fair round-robin scheduling, global and per-user
    concurrency and capacity limits, back-pressure, memory protection;
  - per-image Telegram status message with queue position, progress and a cancel button;
  - approved initial limits (D13, all configurable): 50 images per user per day, 1,000 per
    month, 1 concurrent job per user, 2 concurrent provider requests globally, 50 jobs in
    the global queue, 10 queued jobs per user, up to 3 retries for eligible transient
    failures;
  - retry policy, `Retry-After`, circuit breaker, deadlines; a read timeout after sending is
    not eligible for automatic retry;
  - idempotency for repeated updates and upload retries; concurrent-duplicate handling;
    identical uploads reuse the existing result with no charge, re-analysis only on explicit
    action (D14); in-flight cancellation records and shows the eventual result and cost and
    starts no later stage (D15); crash recovery and `interrupted` jobs;
  - per-user daily/monthly limits, optional per-user cost ceiling, global request and cost
    limits, 80 % warnings, cost reservation for limits, unknown usage never zero;
  - intake hardening: MIME sniffing against magic bytes, size limits before download,
    adversarial image corpus (decompression bombs, truncated files, huge dimensions, CMYK,
    animated, polyglots);
  - queue health metrics (content-free) for later monitoring.
- **Exclusions:** pass 2 (its accounting is wired in P9), API, Mini App, export.
- **Dependencies:** P7 (stored originals, jobs table, usage rows).
- **Security and privacy:** keyed source hashes instead of raw chat and message IDs; no
  `file_id` stored; per-user keyed content hash.
- **Database:** `job_sources`, `queue_state`, job stage columns (created in P7, used now).
  **UI:** Telegram status, cancel, duplicate prompt, limit and warning messages (Persian).
- **Automated tests:** fairness (one user with 100 jobs cannot starve another); limits
  and capacities from environment variables; back-pressure messages; every retry class;
  no retry for permanent failures; `Retry-After`; circuit breaker; duplicate update → one job;
  two simultaneous duplicates → one job; identical bytes from a new message → prompt, no
  request until confirmed; cancel queued (no request) and in-flight (no further request,
  usage recorded); every provider call has a usage row; limits and ceilings with fake clock;
  adversarial corpus rejected safely by the worker.
- **Performance and load tests:** a fake provider with configurable latency and errors;
  queue throughput and memory at configured limits; no memory growth over 1,000 jobs.
- **Failure and recovery tests:** kill the bot in each stage; restart; queued jobs
  resume; sent jobs become `interrupted` and are not re-sent; completed records unchanged
  (checksums before and after).
- **Manual acceptance:** owner sends an album of several images and two duplicates, cancels
  one, hits a low test limit, and sees per-image status and warnings.
- **Documentation:** `PHASE_8.md`; configuration reference (`CONFIGURATION.md`) for every
  new setting; threat-model update.
- **Exit criteria:** all tests recorded and passing; load-test numbers recorded with the
  hardware used; full gate green.

## P9 — Pass 2: contextual correction, structured extraction, categorization; provider abstraction

- **Scope:** Plan §3–§6 and §23: `ImageProcessor` interface and the current provider as an
  adapter; pass-2 request (JSON internally, Q1); tolerant parser; deterministic validation
  (Plan §4.2); categories A–E; quality versus technical failures; two-section Telegram
  report with Section 2 sent separately at the end (Q3); pass-2 usage and cost line (Q4);
  pass 2 inside the queue, limits and cancellation of P8; confidence spike (logprobs) with
  `unavailable` as the default.
- **Exclusions:** user editing, API, export, frontend.
- **Dependencies:** P8.
- **Security and privacy:** the pass-1 text is sent back to the processor (already sent
  content; no new data category); prompts versioned; no provider name in user text.
- **Database:** `correction_results`, `records` and subtypes, `extracted_fields`,
  `classifications`, `quality_assessments`, `validation_findings`, `field_versions`
  version 1. **UI:** Telegram Section 2.
- **Automated tests:** Section 1 rendered from stored text by presentation-only functions;
  pass 2 never overwrites pass 1; changed or new amounts, identifiers, dates, quantities,
  prices, dimensions, product codes and table associations each flagged; masks preserved;
  arithmetic inconsistency reported, not rewritten; direction `unknown` without evidence;
  card, account and IBAN separate; technical failure never classed as quality; pass-2 failure
  keeps Section 1 and shows the Persian explanation; usage per pass, unknown as `NULL`;
  adapter contract tests (a second, fake adapter passes the same suite).
- **Manual acceptance:** the owner's real images (receipts, masked cards, IBANs, poor
  quality) through both passes, results recorded without content in `PHASE_9.md`.
- **Failure and recovery tests:** pass 2 timeout, 429, refusal, malformed JSON, partial
  JSON; crash between passes.
- **Documentation:** `PHASE_9.md`, prompt documentation, threat-model update.
- **Exit criteria:** tests recorded and passing; owner's manual results recorded; no
  accuracy claim without measurement; full gate green.

## P10 — Manual editing, review and audit trail

- **Scope:** Plan §21 and §6: field-level editing, append-only versions with the AI value as
  permanent version 1, actor and time, undo and restore of any version including the AI
  value, review marks (reviewed, incorrect, uncertain, unreadable), audit events, effective
  values, review queue logic; domain services used later by the API. Bot: no editing UI
  (Mini App only), but a "needs review" count in the bot.
- **Exclusions:** HTTP API, export, frontend.
- **Dependencies:** P9.
- **Security and privacy:** edits encrypted with the image key; isolation on every service
  call; no financial-operation side effect.
- **Database:** `field_versions`, `review_states`, `audit_events` in use.
- **Automated tests:** one test per action; versions append-only (triggers); restore
  appends; AI version 1 survives any sequence (property test); validation findings on user
  values never block or change them; isolation for every action; no service can create,
  post or settle any transaction (static allow-list of service functions).
- **Manual acceptance:** owner runs scripted edit, undo and restore sequences through a test
  harness and checks the audit trail.
- **Failure and recovery tests:** concurrent edits of the same field (optimistic versioning,
  the second gets a conflict); crash mid-edit leaves the previous version current.
- **Documentation:** `PHASE_10.md`, threat-model update.
- **Exit criteria:** tests recorded and passing; full gate green.

## P11 — Mini App backend API and authentication

- **Scope:** Plan §11, §12.4 (except export routes), §14.1: separate API process,
  `initData` validation, sessions (Q10), per-user authorization, image streaming of
  derivatives only, review and editing routes, queue, usage, limits, storage and settings
  routes, Recently Deleted and delete-all routes, rate limits, request-size limits, security
  headers, health endpoint, admin aggregates only (Q11).
- **Exclusions:** export, frontend, deployment, any public network exposure.
- **Dependencies:** P10.
- **Security and privacy:** new process with least privilege (no bot token, no processor
  key); IDOR is the main risk.
- **API:** all listed routes; route allow-list test (no financial-operation route, no admin
  content route).
- **Automated tests:** `initData` valid, tampered, expired, missing; session idle and
  absolute expiry; IDOR suite (every route with a foreign ID → 404, including image bytes);
  rate limits; headers and CSP; no content in request logs; metadata never in responses.
- **Performance tests:** latency and throughput of list routes with 10,000 records per user.
- **Failure and recovery tests:** database busy, bot restart during API use, purge while a
  client is reading.
- **Manual acceptance:** owner opens a local test Mini App shell (no public exposure) and
  calls routes through a test client.
- **Documentation:** `PHASE_11.md`, API reference, threat-model update.
- **Exit criteria:** tests recorded and passing; full gate green.

## P12 — Data export

- **Scope:** Plan §22: export builder (JSON, UTF-8 CSV with BOM, ZIP, manifest, Persian
  README), filters, parts selection, AI and user values separated, CSV formula
  neutralisation in CSV only, sensitive-data option, background generation with caps,
  per-export key, single-use download links valid for 10 minutes delivered through the Mini
  App (D12), cleanup sweeper, export history, export routes. Images: the cleaned copy by
  default; exact originals only after explicit selection, the metadata and privacy warning
  and confirmation (D16).
- **Exclusions:** frontend export center (P13).
- **Dependencies:** P11.
- **Security and privacy:** exports leave the system; the "outside our control after
  download" notice; tokens never logged; no permanent or public URLs.
- **Database:** `exports`. **API:** export routes.
- **Automated tests:** JSON round-trip preserves raw text byte for byte and all
  relationships; CSV opens as UTF-8 with Persian text (BOM present); formula neutralisation
  only in CSV; AI versus user columns; filters and caps; IDOR and filter manipulation
  (foreign IDs, injected filter values, oversized ranges) never include another user's data;
  link expiry at 10 minutes, single use, replay rejected; original-image export only after the warning and confirmation; file and key deleted at expiry, at item deletion and at
  delete-all; nothing in logs.
- **Manual acceptance:** owner opens a CSV in a spreadsheet application (Persian text and
  digits correct) and inspects a JSON export.
- **Failure and recovery tests:** crash during generation (partial file removed, status
  failed); disk full; token used after expiry.
- **Documentation:** `PHASE_12.md`, export format reference, threat-model update.
- **Exit criteria:** tests recorded and passing; owner's spreadsheet check recorded; full
  gate green.

## P13 — Mini App frontend

- **Scope:** Plan §12 (all twelve screens), §14.2: glassmorphism, RTL, Vazirmatn subset,
  light and dark, safe areas, the vendored Telegram script with its documentation (Q7),
  performance budget (Plan §12.1), accessibility.
- **Exclusions:** public hosting (P15).
- **Dependencies:** P12.
- **Security and privacy:** strict CSP; no external runtime requests; session token in
  memory only; masked identifiers by default; no provider name.
- **Automated tests:** Playwright against a mocked API for every screen and state
  (loading, empty, error), RTL, both themes, safe-area insets, fallback without
  `backdrop-filter`, accessibility checks, provider-name scan, bundle-size budget,
  vendored-script hash.
- **Manual acceptance:** the owner on Telegram for Android (a typical mid-range phone),
  iOS and Desktop via a non-public test setup agreed with the owner: every screen, editing,
  queue cancel, export download, Recently Deleted, delete-all.
- **Failure tests:** API errors and timeouts, expired session, offline.
- **Documentation:** `PHASE_13.md`, `THIRD_PARTY.md`, screenshots of the real UI for the
  record (not used as UI).
- **Exit criteria:** automated tests recorded; performance budget met on the owner's
  Android device (numbers recorded); owner's manual checklist signed; full gate green.

## P14 — Integration, hardening, performance, security review and disaster-recovery drills

- **Scope:** end-to-end flows bot → queue → passes → storage → API → frontend → export;
  real-image campaign (owner-supplied) with cost per image over both passes and storage per
  image; load tests at target concurrency; consolidated security review against the threat
  model (including IDOR suite, dependency audit, image vulnerability scan); full backup,
  restore and key-rotation drill including a simulated server loss; complete disaster
  recovery runbook; privacy audit (no plaintext at rest, no content in logs).
- **Exclusions:** production changes; new features.
- **Dependencies:** P13.
- **Security and privacy:** real images are owner-supplied, handled in the test profile,
  and deleted (with the purge verified) after the campaign; results recorded without content.
- **Database/API/UI:** fixes only, each with a regression test.
- **Automated tests:** the full suite of P7–P13; end-to-end tests through mocked Telegram and
  a fake provider; the IDOR suite; adversarial image corpus; dependency audit.
- **Performance and load tests:** queue and API at target concurrency; Mini App budget on
  the owner's Android device.
- **Manual acceptance:** owner runs the end-to-end checklist on Android, iOS and Desktop.
- **Failure and recovery tests:** kill each process under load; disk full; provider outage
  (circuit breaker); KMS outage; restore from the off-site backup after a simulated server
  loss using the KMS from a fresh host; 30-day master-key rotation drill; verification on the
  real schedule that every set is gone at 6 days and every epoch version is destroyed by
  7 days; a KMS-access outage drill longer than one day showing that rolls continue from the
  in-memory pool while the key holder runs and the alerts fire; a key-holder restart and a
  server reboot during the outage drill showing maintenance mode and recovery once the KMS
  returns; a check that no key-holding process exceeds its lifetime limit; restores of
  sets from two different daily epochs, one from each location, on a fresh host.
- **Documentation:** `PHASE_14.md`, consolidated `THREAT_MODEL.md` and security review,
  disaster-recovery runbook, measured cost and storage per image.
- **Exit criteria:** all results recorded honestly (no accuracy claims without
  measurement); no unaddressed high or critical findings; DR drill meets the documented
  recovery steps; owner acceptance.

## P15 — Production deployment (separate explicit authorisation)

- **Scope:** Plan §14.3: read-only pre-flight of the VPS; domain, TLS, reverse proxy, one
  authorised HTTPS port; containers for bot and API; secrets and key custody; backups and
  verifier; monitoring and alerts; BotFather registration; smoke test; production backup and
  restore drill; `DEPLOYMENT.md`, `OPERATIONS.md`, `USER_GUIDE_FA.md`.
- **Exclusions:** anything touching unrelated services or the separate Pacman VPS.
- **Dependencies:** P14 accepted, plus the separate deployment authorisation.
- **Security and privacy:** production keys provisioned only by the owner; production
  refuses test keys and the KMS emulator; external KMS selected against Plan §7.3 (including
  provider-enforced destruction times fixed at version creation and a documented maximum
  destruction delay of at most 24 hours) and its account recovery set up by the owner; one
  outbound KMS host allowed; host swap disabled or encrypted; core dumps disabled for the
  key-holder container; the KMS credential readable only by the key holder; local backup volume and an
  off-site target with server-side expiry at 6 days and no versioned or soft-deleted copies
  beyond it (Plan §8.5).
- **Database/API/UI:** none beyond configuration.
- **Automated tests:** self-check and smoke tests in production; backup verifier.
- **Manual acceptance:** owner's production checklist (bot, Mini App on Android and iOS,
  export download, delete-all on a test account).
- **Failure and recovery tests:** restart-on-failure; production restore drill in an agreed
  window.
- **Documentation:** `PHASE_15.md`, `DEPLOYMENT.md`, `OPERATIONS.md` (including key
  rotation, backup verification and restore), `USER_GUIDE_FA.md`.
- **Exit criteria:** smoke test passed; health checks green; backup verifier green; restore
  drill done; owner acceptance.
