# Operations

Updated for P15 (2026-12-12); first drafted in P7. Nothing here has been run against the
owner's server: P15 prepared the production containers (self-hosted OpenBao, key holder,
restore service) and the activation guide, but nothing has been deployed and storage stays
disabled until the owner activates it (see [DEPLOYMENT.md](DEPLOYMENT.md) and
[DEPLOYMENT_FA.md](DEPLOYMENT_FA.md)). Incident procedures are in [RECOVERY.md](RECOVERY.md); the
security findings in [SECURITY_REVIEW.md](SECURITY_REVIEW.md). Settings are in
[CONFIGURATION.md](CONFIGURATION.md); the design is
[phases/CATEGORIZATION_PLAN.md](phases/CATEGORIZATION_PLAN.md) §7–§8.

## 1. KMS requirements (for the P15 provider choice)

The external KMS must offer, for one symmetric master key object:

1. **Key versions** that can wrap and unwrap 32-byte keys with additional authenticated data.
2. **Scheduled destruction fixed at version creation**: each daily version `v_e` is created
   with its destruction time `S_e + 6 days`; the provider's destruction delay must be at most
   24 hours, so the version is gone by `S_e + 7 days` even if this service is stopped.
3. A **destruction state** per version (enabled, destroy pending, destroyed) that the verifier
   can read.
4. **Least-privilege credentials**: create version, wrap, unwrap, read state, request
   destruction, rotate. No export of key material.
5. Rotation of the master key object every 30 days (tooling: the key holder's
   `kms_rotate_if_due`), independent of the daily versions.

The development/test emulator (`python -m image_inspector.kms.emulator`) implements this
contract with a file-based state and a configurable destruction delay (≤ 24 h). It refuses
the production profile and production credentials.

## 2. Key management

- **Hierarchy:** KMS version `v_e` → epoch key `E_e` (wrapped in `epoch_keys`) → per-user
  generation key → per-image key `K_i`. The bot never sees `E_e` or the KMS credential.
- **Processes:** run the key holder (`python -m image_inspector.keyholder`) before the bot.
  It hardens itself (no core dumps, non-dumpable; start-up fails otherwise, exit 80) and
  reports whether `mlock` succeeded.
- **Daily roll** at `ROLL_TIME_UTC`: prepare (key holder) → re-wrap in one transaction
  (bot) → confirm from the committed state (key holder) → backup → hand-over → bot recycle.
  Five future epochs are pre-provisioned, so up to five rolls work through a KMS outage.
- **Lifetime limits:** the key holder exits (code 81) when its oldest key reaches
  `S_e + 6 days`; the bot refuses to read and exits when its oldest served epoch does.
  These limits are never extended.
- **Hand-over:** daily, by an inherited socket pair, only of keys still valid by the
  committed state; failures alert and retry hourly (`KEYHOLDER_HANDOVER_RETRY_SECONDS`);
  exit code 82 when a successor fails.
- **Alerts** (log events, content-free): `roll_failed`/pool alerts (daily, every 6 hours
  from one day before the hard limit), `lifetime_exit`, `kms_destroy_pending`,
  `invariant_violation`, `damaged_keys`, `backup_failed`, `offsite_unreachable`,
  `stray_backup`, `ledger_copy_missing`, `ledger_copy_broken`, `ledger_behind_head`.

### Restart during a KMS outage

The bot starts in **maintenance mode** (no new images, nothing readable) when the key holder
does not hold the database's current epoch key. Destruction stays on schedule. When the KMS
returns, restart the key holder; it reloads only epochs that are not past their limit.

## 3. Backups

- One set per epoch, taken right after the roll commit: `VACUUM INTO` copy, live blobs and a
  ledger copy, streamed through AES-256-GCM (no plaintext archive is written).
- Stored in `BACKUP_DIR` and the off-site target; both copies are deleted at `S_e + 6 days`
  (the off-site target expires them by itself). Expiry comes from the epoch, never from the
  file header.
- The daily verifier checks the inventory, unknown files (`stray_backup`), expiry in both
  locations and the KMS destruction state of every retired version.

## 4. Restore

Full incident procedures: [RECOVERY.md](RECOVERY.md). In short:

Stop the bot first (the tool takes the bot's lock and refuses otherwise). Run with the
key-holder settings plus `BACKUP_DIR`/`OFFSITE_DIR`:

```bash
python -m image_inspector.storage.restore --set PATH        # local set
python -m image_inspector.storage.restore --offsite NAME    # off-site object
```

Exit codes: 0 restored, 2 configuration, 3 refused (set past `S_e + 6 days`, KMS
unreachable, no valid ledger, bot running), 4 verification failed (nothing swapped in).
The tool applies every tombstone from every ledger copy it can verify **before** re-keying,
so a restore cannot bring back deleted data. After a restore, start the key holder and the
bot normally.

## 5. Deletion ledger: fail-closed recovery

The bot refuses to start (and refuses purges) when no ledger copy reaches the head recorded
in the database, or when a copy is truncated or forged. One broken or missing copy is
repaired automatically from the other (alert). If both copies are lost:

1. Do **not** delete or edit `ledger_head`; do not start the bot with a fresh ledger.
2. Find a ledger copy in the backup volume or in the newest backup set (the restore tool
   reads them all).
3. If none reaches the head, restore the newest backup set; its ledger plus the merged
   copies cover every deletion up to that set. Record the incident.

## 6. Migrations and rollback

- Forward-only numbered SQL migrations (`storage/migrations/NNNN_name.sql`), applied by the
  bot in one transaction; `PRAGMA user_version` records the version.
- Before any migration of an existing database, a pre-migration copy is written to
  `BACKUP_DIR/pre-migration` (0600).
- A failing migration rolls back completely; the database stays at its old version.
- **Rollback** of an applied migration: stop all processes, move the current database aside,
  copy the pre-migration file back as the database, start the previous release. Deletions
  made after the migration are re-applied from the ledger at start-up.
- A database newer than the code is refused.

## 7. Dependencies and licences

- Every dependency is pinned with hashes in `uv.lock`, `requirements.lock` and
  `requirements-dev.lock`; installs use `--require-hashes`.
- A new dependency needs a licence review in the same phase and an entry in
  `THIRD_PARTY_LICENSES.md`; GPL/AGPL runtime dependencies are not allowed.
- Security updates: run `uv run --frozen pip-audit -r requirements.lock` (dev only,
  Apache-2.0) in each phase and before every release; update the pin, re-run the full gate.

## 8. Processes and start order

In Compose (P15, [DEPLOYMENT.md](DEPLOYMENT.md)): `openbao` (profile `kms`, unsealed by the
owner), `reaper`, then `keyholder` (profile `storage`), then `bot` and `api`. The key holder
may start before the bot has given the database to the read group: it then logs
`keyholder_alert kind=db_unreadable` and retries, serving no keys meanwhile (the bot stays
in maintenance mode until keys are available).

1. Key holder (`python -m image_inspector.keyholder`).
2. Bot (`python -m image_inspector`): queue, workers, daily roll, backups, verifier,
   retention jobs.
3. Mini App API (`python -m image_inspector.webapi`): least privilege (derived WebApp
   secret only); it never receives an epoch key and never calls the image processor.
   Purges, delete-all, cancel and retry are recorded by the API and carried out by the bot
   (`PHASE_11.md` §2). It serves the Mini App at `/app/` and the API at `/api/v1/`.

Stop in the reverse order. While the key holder or the database is unavailable the API
answers `503` with `Retry-After`; a bot restart during API use is covered by
`test_webapi.py::test_bot_restart_during_api_use`.

## 9. Health and alerts

- API: `GET /api/v1/health` (no authentication, no content).
- Queue: the bot's queue events and limits ([phases/PHASE_8.md](phases/PHASE_8.md)).
- Key management alerts: §2. `keyholder_alert kind=db_unreadable`: the key holder could
  not read the database (permissions or damage); it never treats that as an empty
  database. Check `DATA_READ_GID` on bot and API and the modes in DEPLOYMENT.md.
- Every log line is a declared, content-free event (`test_log_schemas.py`); logs never hold
  image content, extracted values, Telegram user IDs or image IDs in paths.

Alert delivery (where these events are sent) is the owner's choice and not set up; until
then, read the logs as in DEPLOYMENT_FA.md («عیب‌یابی»).

## 10. Exports

Exports are built in the API's memory (it needs about twice `EXPORT_MAX_BYTES` free during
a generation), kept as a temporary file until a single download or 10 minutes, and removed
at restart. The download token is in the URL: the owner's reverse proxy must not log query
strings ([DEPLOY_MINIAPP_FA.md](DEPLOY_MINIAPP_FA.md)).

## 11. Capacity (development measurement)

`scripts/load_api.py` drives the real API with the real key holder and storage. On a
4-vCPU development container (client and server sharing one event loop), 50 concurrent
clients over 20 users with 25 images each gave 583 requests/s, p95 115 ms, p99 198 ms, all
`200`, and no foreign ID in any response (`phases/PHASE_14.md` §4). Re-measure on the
owner's server after deployment.

