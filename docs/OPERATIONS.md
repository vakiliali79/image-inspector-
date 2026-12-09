# Operations (draft)

Draft sections written in Phase P7 (2026-12-09). The complete runbook is P14; production
procedures are P15. Nothing here has been run against a production system: production
refuses to enable storage until a production KMS adapter exists (P15). Settings are in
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
