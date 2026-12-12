# Disaster recovery runbook

Status: complete for the development and test profiles (P14), and as Compose services for
production (P15: `restore` profile, container drill PASS, [phases/PHASE_15.md](phases/PHASE_15.md)
§1). **Not exercised on the owner's server.** The production KMS is the self-hosted OpenBao,
and no off-site target is configured, so total server loss is not recoverable (finding F-1;
owner decision). Background: [OPERATIONS.md](OPERATIONS.md) §2–§6,
[phases/CATEGORIZATION_PLAN.md](phases/CATEGORIZATION_PLAN.md) §7–§8. The owner's exact
commands are in [DEPLOYMENT_FA.md](DEPLOYMENT_FA.md) («بازیابی از پشتیبان»).

## 1. What can be recovered, and what cannot

| Lost | Recoverable? | How | Evidence |
|---|---|---|---|
| A process (bot, worker, key holder, API) | Yes, automatically | Restart; queue jobs resume, interrupted ones are marked, nothing is sent twice | §3 of [SECURITY_REVIEW.md](SECURITY_REVIEW.md) |
| The key holder's memory while the KMS is up | Yes | Restart the key holder; it reloads epochs not past their limit | AC-K3 |
| KMS access (for up to 5 days) | Yes | Rolls continue from the pre-provisioned pool; restart during the outage gives maintenance mode | AC-K1, AC-K2 |
| One copy of the deletion ledger | Yes, automatically | Repaired from the other copy (alert) | `test_secure_storage.py` |
| The data disk (database and blobs), backup volume intact | Yes | §4.2 | `test_dr_drill.py::test_data_disk_loss_restore_from_offsite` |
| The data disk and the local backup sets, backup volume's ledger intact | Yes, from off-site | §4.2 with `--offsite` | same test |
| **Data disk and whole backup volume** (total server loss) | **No (refused)** | The restore needs a live ledger copy; see finding F-1 | `test_total_server_loss_is_refused_fail_closed` |
| Anything older than 6 days | **No, by design** | Sets expire at `S_e + 6 days`; KMS versions are destroyed by `S_e + 7 days` | AC-K5 |
| Images after the user's deletion or purge | **No, by design** | Tombstones are applied before re-keying on every restore | `test_secure_storage.py` restore tests |

Recovery point: the newest backup set, taken right after each daily roll, so up to about one
day of new images can be lost. Deletions are never lost (the ledger is applied on restore).
Recovery time: dominated by the set's size; the restore streams and verifies the set before
swapping it in.

## 2. Before an incident (preparation checklist)

- [ ] Off-site target configured and reachable; the daily verifier reports no
      `offsite_unreachable`, `stray_backup` or `ledger_copy_*` alert.
- [ ] KMS credentials for the key holder stored outside the server (owner custody), so a
      fresh host can reach the same KMS key object.
- [ ] The release tag or commit of the running code is recorded (restores must use the same
      or a newer schema).
- [ ] The `.env` values (without secrets) are recorded; secrets are kept by the owner.
- [ ] This runbook was rehearsed on the test profile (P14: done in automated tests only).

## 3. Triage

1. Stop the bot and the API (`docker compose stop bot api`). Leave OpenBao running and
   unsealed; stop the key holder only for a restore (§4.2).
2. Decide what is lost, using §1. Do **not** delete `ledger_head`, edit the database, or start
   the bot with a fresh ledger.
3. Record the incident time and what is lost (no content, no user IDs).

## 4. Procedures

### 4.1 Process failure

Restart the failed process. The bot sweeps orphaned workers and helpers at start-up. If the
bot starts in **maintenance mode**, the key holder lacks the current epoch key: check KMS
access, then restart the key holder.

### 4.2 Data disk lost (backup volume survives)

1. Provision an empty data directory (mode `0700`, owned by the service user).
2. Start nothing yet. Keep the key holder settings, `BACKUP_DIR` and `OFFSITE_DIR` available
   to the restore tool.
3. Pick the newest set: a local set if the backup volume still has one, otherwise the
   newest off-site object.
4. Run one of:
   ```bash
   # Compose (production): bot, API and key holder stopped, OpenBao unsealed
   docker compose --profile storage stop bot api keyholder
   docker compose --profile restore run --rm restore --set /app/backup/sets/NAME.iibk
   # Without Compose (development, test)
   python -m image_inspector.storage.restore --set PATH
   python -m image_inspector.storage.restore --offsite NAME
   ```
5. Exit code `0`: start the key holder, then the bot, then the API. Exit `3`: read the
   message; a set past `S_e + 6 days` or an unreachable KMS is refused, never forced.
   Exit `4`: verification failed and nothing was swapped in; try the previous set.
6. Check: the bot's state reports no problems; the verifier passes on its next run.

### 4.3 Fresh host

1. Install the same release; restore the configuration; the owner supplies the secrets and
   the KMS credential.
2. Mount or copy the surviving backup volume (it holds the ledger copy). Then §4.2.
3. If the backup volume did not survive: stop. This is finding F-1; the owner decides
   (options in [SECURITY_REVIEW.md](SECURITY_REVIEW.md) §4). Do not hand-craft a ledger.

### 4.4 Key compromise suspected

1. Stop all processes.
2. Rotate the KMS master key object (the KMS adapter's `rotate`; the key holder's
   `kms_rotate_if_due` does this on the 30-day schedule) and revoke the old credential.
3. Restart the key holder with the new credential; let the daily roll re-wrap.
4. Record the incident. Data already read by an attacker cannot be recalled.

## 5. Drills (P14, automated, test profile)

| Drill | Result |
|---|---|
| Data disk and local sets lost; restore from the off-site set with a fresh key holder; a purge made after the set stays purged | **Pass** |
| Total server loss | **Refused (exit 3)**: finding F-1 |
| Restores of every retained epoch from local and off-site | Pass (AC-K10) |
| Key-holder and bot kills at each roll step, disk full during commit | Pass (AC-K7) |
| KMS outage of 12 days with restarts | Pass (AC-K1, AC-K2) |

Not done (P15, real schedule and real KMS): the 30-day master-key rotation drill, the
6-day set expiry and 7-day version destruction verified on the real schedule, and a
production restore drill.
