# Phase P7 — Secure storage, encryption and the deletion lifecycle

Status: **implemented, awaiting owner review** (not accepted, not merged, not deployed) on branch `ccr-e53f2e54-nn9xuh`, from the approved
baseline `e0c1789` (plan revision 8). Authoritative specifications:
[`DELIVERY_PLAN.md`](DELIVERY_PLAN.md) (P7) and [`CATEGORIZATION_PLAN.md`](CATEGORIZATION_PLAN.md)
(§3.3, §7, §8, §9, §10, §16). This file records the plan, the conflicts found before coding,
what was built, and the real output of every test that was run.

## 1. Implementation plan

| Area | Plan § | Module(s) |
|---|---|---|
| AES-256-GCM sealing, AAD, key-check values | §7.2 | `crypto/aead.py` |
| Clock (system; file-based fake clock, test profile only) | §8.7 | `clock.py` |
| `KeyManager` adapter and KMS emulator (separate process; versions with destruction fixed at creation, configurable delay ≤ 24 h, destruction state, outage, failure injection; refused in production) | §7.3 | `kms/` |
| Key-holder process (only holder of plaintext epoch keys and of the KMS credential; peer-checked Unix socket; no export operation; non-dumpable, no core dumps, locked and dump-excluded key arena; pre-provisioning; four-phase roll support; hand-over by committed state; watchdog and refusal of expired keys) | §7.3 | `keyholder/` |
| Migration runner (numbered forward-only SQL, one transaction, pre-migration backup) and all §10 tables, triggers and composite foreign keys | §10 | `storage/migrate.py`, `storage/migrations/` |
| Encrypted blob store, vault (per-user repository), Recently Deleted, purge, delete-all, quota | §7.1, §7.5, §8.1, §8.3 | `storage/blobs.py`, `storage/vault.py` |
| MAC-chained deletion ledger with two copies, start-up replay | §8.2, §8.6 | `storage/ledger.py` |
| Daily roll (four phases), invariant and repair check | §7.3 | `storage/keys.py` (roll), `storage/secure.py` (schedule) |
| Backups (`VACUUM INTO`, encrypted set, local + off-site stand-in with storage-side expiry), inventory, verifier, restore tool (tombstones before re-key) | §8.5, §8.6 | `storage/backup.py`, `storage/offsite.py` |
| Pricing versions, estimated cost, per-attempt usage, Telegram usage line | §9 | `pricing.py`, `vision/client.py`, `bot/` |
| Aggregates (400 days per user, removed by delete-all) | §8.8 | `storage/db.py` |
| Environment profiles and key separation | DELIVERY_PLAN P7 | `config.py`, `keyholder/config.py` |
| Bot: persistence of every processed image, raw text exact, Recently Deleted and delete confirmations, quota, maintenance and storage-failure messages, privacy texts | §3.3, §16 | `bot/` |

## 2. Specification conflicts found before coding, and how they are handled

None of these weakens an approved requirement; each is either a dependency the plan already
assigns to a later phase or an implementation detail the plan leaves open.

| # | Conflict | Handling |
|---|---|---|
| P7-1 | P7 depends on closure step C (`DELIVERY_PLAN.md`), whose checklist (`DEEPSEEK_MIGRATION.md` §8) is still open: no owner Telegram test, no acceptance statement. | The owner explicitly approved starting P7 on 2026-12-09. Step C stays open and is **not** marked done; P7 acceptance additionally needs C closed or waived in writing. |
| P7-2 | Production must refuse the KMS emulator, and the real KMS is selected only in P15. | Storage is switched by `STORAGE_ENABLED` (default `false`). With it off, the bot behaves exactly as before (no content stored; the old privacy texts stay correct). Production refuses `STORAGE_ENABLED=true` unless a production KMS adapter exists — none does until P15 — so production cannot store anything in P7. The privacy texts change together with the mode that enables storage (Plan §16). |
| P7-3 | The key holder is specified as its own container with its own Unix user, sharing a tmpfs socket volume with the bot (Plan §7.3); Compose and deployment changes are P15 and outside this task. | Implemented as a separate process with its own entry point (`python -m image_inspector.keyholder`) and its own settings; peer credentials are checked against configured user IDs. The container wiring, the separate Unix user and the read-only database mount are recorded for P15. |
| P7-4 | AC-K2 (a) restarts "bot and API"; the API process exists only from P11. | The bot-side storage client is tested as a separate, restarted process. The API uses the same client in P11 and inherits the test then. |
| P7-5 | Plan §8.2 places the ledger MAC key in the "ledger header"; §7.3 re-wraps it inside the roll transaction. A header file outside the database cannot change atomically with the roll. | The wrapped ledger MAC key is stored in the `ledger_head` row (the database's ledger header), so the roll re-wraps it in the same transaction. The ledger files keep only content-free entries and MACs. |
| P7-6 | Plan §7.3 requires bot recycling after each roll; the Compose file has `restart: "no"` (a P15 decision). | The bot re-executes itself (`execve` of the same command) after a graceful shutdown, which replaces the whole address space without needing a restart policy. |
| P7-7 | `mlock` and `MADV_DONTDUMP` need kernel support and, for `mlock`, `CAP_IPC_LOCK` or a sufficient `RLIMIT_MEMLOCK`. | Applied best effort as the plan states ("where the platform allows"); the key holder reports whether locking succeeded; core dumps and `PR_SET_DUMPABLE` are mandatory and tested. |


## 3. What was built

### 3.1 Components

| Component | Module | Security controls |
|---|---|---|
| Sealing | `crypto/aead.py` | AES-256-GCM, 96-bit random nonces, AAD naming purpose, table, column, row and owner; key-check values |
| Clocks and schedule | `clock.py`, `epochs.py` | `S_e = e·86400 + R`; hard limit and destruction start `S_e + 6 d`, destroyed by `S_e + 7 d`; pool 5; trash 30 d; ledger 14 d. The file clock (`II_TEST_CLOCK_FILE`) works only in the test profile |
| KMS adapter and emulator | `kms/base.py`, `kms/emulator.py` | Versions created with a fixed destruction time; delay ≤ 24 h; destruction state; outage and `fail_destroy` injection; 30-day rotation; refuses the production profile; credential stored only as a hash |
| Key holder | `keyholder/` | Separate process; only holder of `E_e` and the KMS credential; `SO_PEERCRED` peer check; no export operation; `RLIMIT_CORE=0`, `PR_SET_DUMPABLE=0` (mandatory, exit 80), key arena `MADV_DONTDUMP` + `mlock` best effort; watchdog exit 81 at the hard limit; per-client lifetime refusal; daily hand-over over an inherited socket pair (only keys still valid by the committed state; exit 82 if a successor fails); read-only database connection; test faults only in the test profile |
| Key service and roll | `storage/keys.py` | Bot-side caches with TTL capped at the epoch's hard limit, lifetime check before every use (fix found by AC-K4); four-phase roll: prepare → re-wrap in one `BEGIN IMMEDIATE` → confirm from committed state → backup/hand-over/recycle; invariant check; damaged rows counted and removed at a repair roll |
| Migrations | `storage/migrate.py`, `storage/migrations/0002_secure_storage.sql` | Forward-only, one transaction, pre-migration copy (0600) kept 6 days, newer schema refused; all Plan §10 tables, composite foreign keys, immutability triggers |
| Vault and blobs | `storage/vault.py`, `storage/blobs.py` | Per-user queries by internal `account_id`; exact original (with EXIF), stripped prepared image and thumbnail; raw text byte-exact and immutable; Recently Deleted (30 d), purge, delete-all, quota checked before download and before storing; orphan sweep |
| Deletion ledger | `storage/ledger.py` | HMAC chain, MAC key wrapped in `ledger_head` (re-wrapped in the roll), two copies plus one per backup set, merge of valid copies, fail-closed when no copy reaches the head; checkpointed pruning |
| Backups and verifier | `storage/backup.py`, `storage/offsite.py` | One encrypted set per epoch (streamed, no plaintext archive), local + off-site stand-in with storage-side expiry at `S_e + 6 d`; inventory; stray-set alerts; KMS destruction-state checks with repeated requests and `kms_destroy_pending` alerts |
| Restore tool | `storage/restore.py` | Bot lock required; expired sets refused; tombstones from every verifiable ledger applied **before** re-keying; integrity and invariant checks before the swap; exit codes 0/2/3/4 |
| Storage service | `storage/secure.py` | Start-up replay of the ledger, maintenance mode without the current epoch key, minute ticks, roll retries, alert schedules (daily, then every 6 h from one day before the hard limit; origin survives restarts) |
| Pricing | `pricing.py` | Immutable USD pricing versions, ceil-rounded estimates, unknown usage never zero, per-attempt usage, usage line |
| Bot | `bot/storage_bridge.py`, `bot/handlers.py`, `bot/messages_fa.py` | Only with `STORAGE_ENABLED=true`; delete button, `/deleted`, restore and purge confirmations, delete-all, quota and maintenance messages, `/help` text; foreign IDs refused; production refuses storage |

### 3.2 Database migration

`0002_secure_storage.sql` (schema v1 → v2). Existing rows are preserved; re-running is a
no-op; a failing migration rolls back completely; the pre-migration copy is the rollback
path ([`OPERATIONS.md`](../OPERATIONS.md) §6). Pre-migration copies are deleted after 6 days
(by the daily prune and by the backup verifier), so they never outlive a delete-all longer
than a backup set does.

### 3.3 Design notes recorded during implementation

1. **Cache lifetime (found by AC-K4):** the bot's key cache used wall-clock TTL and had no
   lifetime check, so a long-lived bot could still read at its hard limit. The cache now
   uses the service clock, expires no later than the epoch's hard limit, and every key use
   checks the process lifetime first.
2. **Restart-safe alert origin:** the escalation origin of pool top-up alerts is derived
   from the database (current epoch and pool size), so a restart cannot reset the
   escalation to "daily".
3. **Verifier version list:** every epoch's KMS version is recorded at start and before
   each roll, so destruction is verified even for an epoch that never had a backup set
   (found by the fail-destroy test).
4. **Pre-migration copies** expire after 6 days (found during the documentation review).
5. Quota uses a conservative size estimate before download; costs are rounded up.
6. Damaged key rows found by the invariant check are removed at the next (repair) roll and
   reported (`damaged_keys`); after a committed roll the hand-over happens within an hour.
7. The restore tool refuses to run without a live, verifiable ledger.

## 4. Tests and evidence

All tests below were executed in this container (Linux, Python 3.12, running as root;
Docker daemon not available). Real processes: KMS emulator, key holder and the bot side
(`tests/kh_bot.py`) as separate subprocesses on a shared file clock.

### 4.1 Gate and audits

Command and exact final lines (2026-12-09, after the last code change):

```text
$ make check          # lock-check + ruff check + ruff format --check + mypy (strict) + pytest --cov
Success: no issues found in 100 source files            # mypy
================== 934 passed, 2 skipped in 230.32s (0:03:50) ==================
TOTAL  6928 statements, 73% line coverage
exit=0

$ uv run --frozen pip-audit -r requirements.lock --disable-pip --no-deps
No known vulnerabilities found
$ uv run --frozen pip-audit -r requirements-dev.lock --disable-pip --no-deps
No known vulnerabilities found
```

Coverage note: the restore tool, the key-holder server and the emulator run in
subprocesses in the tests, so their lines are not counted by coverage (for example
`storage/restore.py` shows 16 %); they are exercised by the AC-K tests and the restore
tests through real processes.

### 4.2 Acceptance criteria AC-K1 … AC-K11

| AC | Test(s) in `tests/test_key_management.py` | What the test shows | Result |
|---|---|---|---|
| AC-K1 KMS outage | `test_ac_k1_kms_outage_twelve_days`, `test_alert_schedule_first_daily_then_six_hourly` | 12-day KMS outage: five rolls and five backup sets from the pre-provisioned pool with no KMS; alerts daily, then every 6 h; the key holder exits at the hard limit; every version is destroyed at its original `destroy_at` (never extended) | **Passed** (executed in the gate above) |
| AC-K2 Process restart | `test_ac_k2_restarts_during_outage` | (a) bot restarts keep serving; (b) hand-over without the retired key, no key bytes in files or logs; (c) key holder killed during an outage → maintenance (F4); after the KMS returns only unexpired epochs are reloaded | **Passed** (executed in the gate above) |
| AC-K3 Server restart | `test_ac_k3_server_restart` | Full restart with the KMS → service resumes; without the KMS → maintenance, destruction still on schedule | **Passed** (executed in the gate above) |
| AC-K4 Expired key material | `test_ac_k4_expired_key_material` | Long-lived bot refused at its limit, watchdog exit 81; a stale epoch row is not loaded although the emulator (1-day delay) could still unwrap it | **Passed** (executed in the gate above) |
| AC-K5 Recovery after destruction | `test_ac_k5_no_recovery_after_key_destruction` | With rotation on and off: an attacker holding the database, WAL, blobs, backups, KMS state and memory dumps of the live processes recovers no older key; no unwrap succeeds | **Passed** (executed in the gate above) |
| AC-K6 Extraction protection | `test_ac_k6_extraction_protection`, `test_ac_k6_non_root_ptrace_refused` | Core limit `0 0`, non-dumpable, `MADV_DONTDUMP`; SIGABRT leaves no core; a non-root ptrace attach succeeds on a control process and gets EPERM on the key holder | **Passed** (executed in the gate above) |
| AC-K7 Interrupted re-wrapping | `test_ac_k7_bot_killed_at_each_roll_step`, `…_random_kill_points_including_mid_commit`, `…_key_holder_killed_during_roll`, `…_disk_full_during_commit` | SIGKILL at 8 named points and at random points, key holder killed mid-roll, disk full during the commit (60 images, `max_page_count`): the database is always entirely in epoch *c* or *c+1*, all data readable, roll completes later | **Passed** (executed in the gate above) |
| AC-K8 Partial database update | `test_ac_k8_partial_database_update` | A stale-generation row, a row under a retired epoch and a corrupted row are detected by the invariant check; the repair roll reports them as damaged | **Passed** (executed in the gate above) |
| AC-K9 Hand-over failure | `test_ac_k9_handover_failure_old_process_keeps_serving`, `test_ac_k9_handover_after_failed_and_committed_roll` | Successor crash, bad check and takeover faults: the old process keeps serving, retries hourly, exits at its hard limit; hand-over after a failed roll passes the still-current key and after a committed roll does not pass the retired key | **Passed** (executed in the gate above) |
| AC-K10 Restore of every retained epoch | `test_ac_k10_restore_sets_of_every_retained_epoch` | All 6 retained sets restored from the local and from the off-site copy with no key holder running; an expired set is refused; KMS down → refused | **Passed** (executed in the gate above) |
| AC-K11 Persistent roll failure | `test_ac_k11_persistent_roll_failure` | Rolls fail every day: alerts daily then every 6 h; the successor key holder exits at its limit; version *c* destroyed on time; nothing extended | **Passed** (executed in the gate above) |

### 4.3 Other automated tests of the phase

| File | Tests | Covers |
|---|---|---|
| `tests/test_secure_storage.py` | 47 | round trip and plaintext scans (data, WAL, backup, off-site, KMS state, logs); EXIF/GPS original byte-exact; raw text exact (whitespace, bidi, zero-width, HTML, digit variants) and immutable; tamper/swap AAD (columns and blobs); wrapped key columns; isolation incl. random-operation property test; Recently Deleted, restore, 30-day auto-purge; G1 for all purge cases; crash at each purge step; purge refused without durable ledger; orphan sweep; ledger repair, fail-closed (missing, broken, truncated, forged) and prune; quota; migration v1→v2, re-run, rollback copy, failing migration, pre-migration expiry; restore cannot resurrect; restore refusals; backup expiry in both locations; stray sets; one set per epoch; off-site-only restore; destruction schedule with the 24-h emulator delay; off-site unreachable |
| `tests/test_failure_cases.py` | 7 | bot killed while persisting; wrong key → maintenance; missing key rows → fail-closed; one ledger copy removed → alert and repair; KMS that fails to destroy → `kms_destroy_pending` and repeated requests; service stopped through a destruction time; derivatives carry no metadata |
| `tests/test_profiles.py` | 17 | profile separation; bot refuses `KMS_CREDENTIAL`; production refuses storage, the emulator and test credentials; test faults only in the test profile |
| `tests/test_bot_storage.py` | 8 | bot flows with storage on (store, delete, `/deleted`, restore, purge, foreign IDs, delete-all, quota before download/cost, maintenance, `/help`, route allow-list) |
| `tests/test_pricing.py` | 13 | pricing versions, estimates, unknown usage, retries, usage line, aggregates, pricing CLI |

### 4.4 Skipped tests and environment limits

- `tests/test_container_containment.py`: skipped, Docker daemon not reachable.
- `tests/test_tempfiles.py` (directory-permission case): skipped, root bypasses permissions.
- `mlock` succeeded or not depending on `RLIMIT_MEMLOCK`; it is reported, not asserted.
- The off-site target is a local directory stand-in; no real KMS or object store was used.
- Container separation (own Unix user, read-only mount) is not tested here (P15).

### 4.5 Open items before acceptance

- Owner manual acceptance in a test bot (DELIVERY_PLAN P7 "Manual acceptance") — **not done**.
- Closure step C — still open (P7-1).
- API-side key client tests — P11 (P7-4). Container wiring — P15 (P7-3).

## 5. Owner decision after P7 (2026-12-10)

- PR #4 (by the owner) merged this branch, including P7, into `main`. That merge was not
  made in this session and is **not** a P7 acceptance record.
- The owner approved, on 2026-12-10, implementing P8–P14 as one continuous run. Gate rule 1
  of `DELIVERY_PLAN.md` (written acceptance of the previous phase before the next starts) is
  therefore **waived by the owner for the start of P8–P14 only**. P7's manual acceptance and
  closure step C remain **open and are not marked done**; every later phase is recorded as
  "implemented, not accepted". The owner's outstanding manual actions are listed in
  [`../OWNER_RUNBOOK_FA.md`](../OWNER_RUNBOOK_FA.md).
