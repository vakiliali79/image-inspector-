# Phase 15: production preparation (code and documents only)

Status: **prepared, not deployed.** Authorisation for this phase covers implementation and
testing on a sandbox only. No server was contacted, nothing was deployed, `STORAGE_ENABLED`
was not enabled anywhere, no data or Docker volume was touched, and nothing was merged or
released. Activation is the owner's separate decision ([../DEPLOYMENT_FA.md](../DEPLOYMENT_FA.md)).

Starting point: commit `2c98ced` (KMS steps 1–3 with OpenBao and the reaper, done). The
remaining work, in dependency order:

| Step | Scope | Section |
|---|---|---|
| 4 | Key holder in its own container and user; database read access for it (WAL/SHM); production storage gate; restore tool service | §1 |
| 5 | Mini App redesign (glass design system, every screen) | §2 |
| 6 | Deployment preparation: full-stack drill, deployment and activation guides, final review | §3 |

Storage features themselves (encrypted originals and derivatives, history, Recently Deleted,
30-day retention and purge, backups, restore, export, editing, audit) were built and tested
in P7–P14.

## 1. Step 4: key holder container and database permissions

**Code.**

- `storage/db.py`: `Database(read_gid=…)`. Directory `2710` in that group, only the database
  and its `-wal`/`-shm` files `0640`; `SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE` so `-wal`/`-shm`
  outlive the writer's last close (a reader in another user ID cannot create them); the WAL
  is truncated on close instead. Without `read_gid` nothing changes (`0700`/`0600`).
- Settings `DATA_READ_GID` for the bot, the API, the pricing tool and the restore tool (the
  restore keeps the group on the restored database). Empty means unset.
- `keyholder/server.py`: `db_rows` fails closed (§6 of SECURITY_REVIEW); new alert kind
  `db_unreadable`; start-up, the watchdog tick, the hand-over and the successor treat an
  unreadable database as "unavailable, retry".
- `ipc.request(refuse_uid=…)` and `KeyHolderClient(separate_uid=True)`: in production the
  bot and the API refuse a key holder in their own user ID, checked with `SO_PEERCRED`
  before anything is sent.
- `config.py`: the hard production refusal of `STORAGE_ENABLED` is replaced by real
  preconditions (`KEYHOLDER_SOCKET`, `BACKUP_DIR`, `DATA_READ_GID`); the default stays off.
- `compose.yaml`: services `storage-init` and `keyholder` (profile `storage`) and `restore`
  (profile `restore`), volumes `bot-backup` and `keyholder-run`, secret `kms_credential`;
  bot and API join groups 10020/10030 and mount the socket and backup volumes. A plain
  `docker compose up` still starts only `bot` and `api`, with `DATA_READ_GID` empty, so the
  data volume keeps its modes until the owner activates storage.
- `scripts/storage_drill/`: the repeatable full-stack drill (test machines only; it refuses
  to run where the real project's volumes exist).

**Defect found and fixed during the gate.** The first version set the modes of `-wal` and
`-shm` through a newly opened file descriptor. Closing any descriptor of a file releases
every POSIX lock the process holds on it, so a second `Database.open()` in the same process
(the bot and API share a process in the tests) dropped the first connection's SQLite locks
and `test_webapi.py::test_list_performance_10000_records` died with SIGBUS on the WAL
index. Modes are now set by path after an `lstat` check, and the database file itself is
opened only when it does not exist yet (the earlier code had the same latent hazard for the
main file). Regression test: `test_second_open_keeps_the_first_connections_locks`.

**Tests.** `tests/test_db_read_group.py` (modes, WAL kept and truncated, API keeps the group,
a reader in another user ID reads but cannot write and cannot open private files, fail-closed
reads including an untraversable directory), `tests/test_compose_storage.py` (the Compose
layout as Compose renders it), `tests/test_profiles.py` (production preconditions,
same-user refusal before any byte is sent).

**Container drill** (`scripts/storage_drill/run.sh`, 2026-12-12, sandbox Docker 29.9.3,
OpenBao 2.7.3 Shamir 3/2, container SQLite 3.40.1): `RESULT: PASS`.

| Check | Result |
|---|---|
| OpenBao initialised, unsealed with 2 shares, configured; tokens written to secret files; no token in any output | pass |
| Key holder (10003) starts before the bot's first run, waits (`db_unreadable`), then serves | pass |
| Bot stand-in (10001, production profile, same-user check on): bootstrap 6 epoch keys, store 3 images, soft-delete 1, backup, store 1 more, purge 1 | pass |
| Key holder reads 6 epoch rows with the bot stopped; `DELETE` refused; data directory listing and `blobs/` refused | pass |
| Bot container: no `/run/secrets`; groups 10001, 10020, 10030 only | pass |
| Modes: directory `2710 10001:10020`, database/`-wal`/`-shm` `0640 10001:10020`, WAL 0 bytes after close, `blobs/` `0700` | pass |
| Key holder restart: `keys: 6` reloaded through OpenBao; `locked: true`, `dontdump: true` | pass |
| Restore (`--profile restore`, bot and key holder stopped): "tombstones applied: 1 images" | pass |
| After restore: purged image absent; kept image readable; soft-deleted image back in Recently Deleted; post-backup image absent (point in time) | pass |
| Reaper pass: `failed: 0` | pass |
