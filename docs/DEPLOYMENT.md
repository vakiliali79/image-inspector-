# Deployment (prepared, not deployed)

Status: **prepared for the owner's activation.** P15 built and tested on a sandbox:
- the containers;
- the database permissions for the separate key holder;
- the production storage gate;
- the restore service;
- the step-by-step guides.

No server was contacted. Nothing was deployed, `STORAGE_ENABLED` was not enabled anywhere, and
no data or volume was touched. The owner runs the steps in
[DEPLOYMENT_FA.md](DEPLOYMENT_FA.md) (Persian, exact commands) when they decide to.

## 1. Components

| Service (compose) | Profile | User / groups | Network | Notes |
|---|---|---|---|---|
| `bot` | default | 10001 / 10020, 10030 | Telegram, image processor | Queue, workers, daily roll, backups, verifier, retention |
| `api` | default | 10001 / 10020, 10030 | Behind the owner's TLS proxy | Mini App at `/app/`, API at `/api/v1/`; never holds an epoch key |
| `openbao-init`, `openbao` | `kms` | OpenBao image (digest-pinned) | none (Unix socket, group 10010) | Shamir 3/2; owner unseals ([OPENBAO_FA.md](OPENBAO_FA.md)) |
| `reaper` | `kms` | 10002 / 10010 | none | Deletes due `ii-e-*` keys only |
| `storage-init` | `storage`, `restore` | root, one-shot | none | Owner and mode of the socket and backup volumes |
| `keyholder` | `storage` | 10003 / 10010, 10020, 10030, 10040 | none | Reads `epoch_keys` read-only; KMS credential `root:10040 0440` |
| `restore` | `restore` | 10001 / 10010, 10020, 10040 | none | On demand; refuses while the bot runs |

Least privilege (tested in `tests/test_compose_storage.py` and the container drill):
- The bot and the API have no `/run/secrets`, no OpenBao socket group and no credential group.
- The key holder cannot write the database, list the data directory or read `blobs/`.
- The bot's client refuses a key holder that runs under its own uid (production).

## 2. Readiness checklist

Legend: **done** (in the code and tested here), **owner** (owner action or decision).

| # | Item | State |
|---|---|---|
| 1 | Full gate green on the final commit | done ([phases/PHASE_15.md](phases/PHASE_15.md) §3) |
| 2 | Dependencies pinned with hashes; images pinned by digest | done |
| 3 | Production KMS (self-hosted OpenBao, restricted policies, reaper destruction) | done (KMS steps 1–3) |
| 4 | Key holder container, separate user, database read group incl. WAL/SHM | done (step 4; drill PASS) |
| 5 | Restore as a compose service; restore drill with tombstones | done (drill PASS) |
| 6 | Mini App glass redesign, every screen, light/dark, fallback | done (step 5) |
| 7 | Deployment and activation guide, rollback | done ([DEPLOYMENT_FA.md](DEPLOYMENT_FA.md)) |
| 8 | Deploying to the VPS; enabling `STORAGE_ENABLED` | **owner** (not authorised in P15) |
| 9 | Off-site backup target / decision on total-server-loss recovery (F-1) | **owner** |
| 10 | Swap disabled or encrypted (OpenBao does not mlock) | **owner** |
| 11 | Mini App checked in Telegram on Android, iOS, Desktop | **owner** |
| 12 | Real-image campaign: accuracy, cost, storage per image | **owner** |
| 13 | Container OS-package scan on the target host (F-2) | **owner** |
| 14 | Monitoring and alert delivery for the declared events (OPERATIONS §2, §9) | **owner** (events exist; no delivery channel chosen) |
| 15 | P7–P13 manual acceptance (Closure C) | **owner** (waiver recorded) |

## 3. Activation order

The full commands are in [DEPLOYMENT_FA.md](DEPLOYMENT_FA.md).

1. **A:** Record the running commit. Copy the data volume read-only. Update and rebuild, then
   restart `bot` and `api` with the existing settings.
2. **B:** `DATA_READ_GID=10020` in `.env`; restart `bot` and `api`; check the modes:
   - directory `2710 10001:10020`;
   - database, `-wal` and `-shm` `0640`;
   - `blobs/` `0700`.
3. **C:** `secrets/kms_credential` to `root:10040 0440`; start `keyholder`; check
   `keyholder_started` (`dontdump: true`).
4. **D (owner decision):** `STORAGE_ENABLED=true`; restart `bot` and `api`; expect
   `storage_started bootstrapped=true`; run a manual Telegram check; the next day, expect
   `storage_roll` and `backup_taken`.

Steps A–C do not change what users see. Rollback at any step: `STORAGE_ENABLED=false` and
restart (the data stays); clear `DATA_READ_GID`; or check out the recorded commit. P15 adds no
migration (still `0001`–`0006`).

## 4. Configuration

Every setting is in [CONFIGURATION.md](CONFIGURATION.md). In production, enabling storage needs
`KEYHOLDER_SOCKET`, `BACKUP_DIR` (both set by `compose.yaml`) and `DATA_READ_GID`. Production
still refuses test keys and the KMS emulator, and the bot refuses a KMS credential.
