"""The restore tool (Plan §8.6): a separate, short-lived process.

    python -m image_inspector.storage.restore --set PATH
    python -m image_inspector.storage.restore --offsite NAME

It reads the key-holder settings (it is, with the key holder, the only holder of the KMS
credential), plus ``BACKUP_DIR`` and ``OFFSITE_DIR``. Steps:

1. take the bot's lock (the bot must be stopped); refuse a set past ``S_e + 6 days``;
2. unwrap ``E_e`` through the KMS, decrypt the set into a private staging directory;
3. load every ledger copy (live, backup volume, this set, every other set it can open),
   verify and merge; no valid ledger and user content present: stop;
4. apply every tombstone to the staging data (keys first, then rows, then blobs);
5. verify: no tombstoned ID remains, the staging head is not ahead of the merged ledger,
   ``PRAGMA integrity_check``;
6. only now re-key directly from *e* to the current epoch *c* in staging;
7. invariant check, swap the staging data into place, rewrite the ledger copies, exit.

Exit codes: 0 restored, 2 configuration, 3 refused (expired set, KMS unreachable, missing
ledger, bot running), 4 failed verification.
"""

import argparse
import contextlib
import fcntl
import io
import os
import shutil
import sqlite3
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Final

from image_inspector import epochs
from image_inspector.clock import Clock, clock_from_env
from image_inspector.crypto import aead
from image_inspector.errors import ConfigError, StorageError
from image_inspector.keyholder.config import KeyHolderSettings, load_keyholder_settings
from image_inspector.kms.base import KeyManager, KmsError, KmsRefusedError, VersionRef
from image_inspector.storage.backup import (
    DB_MEMBER,
    LEDGER_MEMBER,
    SETS_DIRNAME,
    SetHeader,
    extract_set,
    read_header,
    set_name,
)
from image_inspector.storage.db import DB_FILENAME
from image_inspector.storage.keys import (
    LEDGER_MAC_AAD,
    image_aad,
    kh_full_aad,
    set_aad,
    user_aad,
)
from image_inspector.storage.ledger import LEDGER_FILENAME, Ledger
from image_inspector.storage.migrate import migrate
from image_inspector.storage.vault import apply_tombstones, tombstoned_remaining

LOCK_NAME: Final[str] = "bot.lock"
EXIT_OK: Final[int] = 0
EXIT_CONFIG: Final[int] = 2
EXIT_REFUSED: Final[int] = 3
EXIT_FAILED: Final[int] = 4


class RestoreRefusedError(StorageError):
    pass


class RestoreFailedError(StorageError):
    pass


@contextlib.contextmanager
def bot_lock(data_dir: Path, *, blocking: bool = False) -> Iterator[None]:
    """The lock the bot holds while it runs; the restore tool takes it too."""
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(data_dir / LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            raise RestoreRefusedError("the bot is running") from None
        yield
    finally:
        os.close(fd)


def _epoch_aad(app_env: str, epoch: int, ref: str) -> bytes:
    return aead.aad("epoch-key", app_env, epoch, ref)


def ledger_paths(data_dir: Path, backup_dir: Path) -> list[Path]:
    return [data_dir / "ledger" / LEDGER_FILENAME, backup_dir / "ledger" / LEDGER_FILENAME]


class Restorer:
    def __init__(
        self,
        *,
        settings: KeyHolderSettings,
        kms: KeyManager,
        clock: Clock,
        backup_dir: Path,
        offsite_dir: Path | None,
    ) -> None:
        self.settings = settings
        self.kms = kms
        self.clock = clock
        self.data_dir = settings.data_dir
        self.backup_dir = backup_dir
        self.offsite_dir = offsite_dir
        self.offset = settings.roll_offset
        self.env = settings.app_env

    # ------------------------------------------------------------------ keys

    def _unwrap_epoch(self, epoch: int, ref: str, wrapped: bytes, check: str) -> bytes:
        if self.clock.now() >= epochs.hard_limit(epoch, self.offset):
            raise RestoreRefusedError("epoch key past its hard limit")
        try:
            key = self.kms.unwrap(VersionRef.decode(ref), wrapped, _epoch_aad(self.env, epoch, ref))
        except KmsRefusedError:
            raise RestoreRefusedError("epoch key version destroyed or refused") from None
        except KmsError:
            raise RestoreRefusedError("KMS unreachable") from None
        if aead.key_check(key) != check:
            raise RestoreFailedError("epoch key check mismatch")
        return key

    def _open_set_key(self, header: SetHeader) -> tuple[bytes, bytes]:
        """(E_e, set key) of a set; refuses expired sets."""
        expires = epochs.start_of(header.epoch, self.offset) + epochs.BACKUP_RETENTION
        if self.clock.now() >= expires:
            raise RestoreRefusedError("backup set expired")
        e_key = self._unwrap_epoch(
            header.epoch, header.epoch_key_ref, header.wrapped_epoch_key, header.epoch_key_check
        )
        try:
            set_key = aead.open_sealed(
                e_key, header.wrapped_set_key,
                kh_full_aad("set", header.epoch, set_aad(header.set_id, header.epoch)),
            )  # fmt: skip
        except aead.CryptoError:
            raise RestoreFailedError("backup set key damaged") from None
        return e_key, set_key

    # ------------------------------------------------------------------ ledger

    def _other_set_ledgers(self, skip: str) -> list[bytes]:
        copies: list[bytes] = []
        sets_dir = self.backup_dir / SETS_DIRNAME
        for path in sorted(sets_dir.glob("*.iibk")) if sets_dir.exists() else []:
            if path.name == skip:
                continue
            with contextlib.suppress(StorageError, OSError), tempfile.TemporaryDirectory() as tmp:
                with path.open("rb") as handle:
                    header = read_header(handle)
                    _, key = self._open_set_key(header)
                    extract_set(handle, header, key, Path(tmp))
                copies.append((Path(tmp) / LEDGER_MEMBER).read_bytes())
        return copies

    # ------------------------------------------------------------------ restore

    def restore(self, data: bytes, staging_root: Path) -> dict[str, int]:
        stream = io.BytesIO(data)
        header = read_header(stream)
        if header.app_env != self.env:
            raise RestoreRefusedError("backup set belongs to another profile")
        e_key, set_key = self._open_set_key(header)
        staging_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix="restore-", dir=staging_root))
        try:
            extract_set(stream, header, set_key, staging)
            return self._apply(header, e_key, staging)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def _apply(self, header: SetHeader, e_key: bytes, staging: Path) -> dict[str, int]:
        e = header.epoch
        db_path = staging / DB_MEMBER
        conn = sqlite3.connect(db_path, isolation_level=None)
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA secure_delete=ON")
            migrate(conn, staging / "pre-migration", int(self.clock.now() * 1000))
            # Step 3: ledger copies.
            row = conn.execute(
                "SELECT wrapped_mac_key, epoch, seq, mac FROM ledger_head WHERE id = 1"
            ).fetchone()
            has_content = bool(conn.execute("SELECT EXISTS (SELECT 1 FROM users)").fetchone()[0])
            if row is None:
                if has_content:
                    raise RestoreRefusedError("backup has content but no ledger header")
                mac_key = None
            else:
                if int(row[1]) != e:
                    raise RestoreFailedError("ledger key not under the set's epoch")
                try:
                    mac_key = aead.open_sealed(
                        e_key, bytes(row[0]), kh_full_aad("ledger", e, LEDGER_MAC_AAD)
                    )
                except aead.CryptoError:
                    raise RestoreFailedError("ledger key damaged") from None
            tombstones: set[tuple[str, str]] = set()
            merged_head = (0, "0" * 64)
            ledger: Ledger | None = None
            if mac_key is not None:
                ledger = Ledger(ledger_paths(self.data_dir, self.backup_dir), mac_key)
                extra = [(staging / LEDGER_MEMBER).read_bytes()]
                extra += self._other_set_ledgers(set_name(header.set_id))
                state = ledger.load(extra=extra)
                # The set's own copy cannot know deletions made after it was taken: a valid
                # live copy (data or backup volume) is required (Plan §8.2, §8.7).
                if not state.valid and has_content:
                    raise RestoreRefusedError("no valid ledger copy")
                if not state.reaches(int(row[2]), str(row[3])):
                    raise RestoreRefusedError("ledger behind the set's recorded head")
                live_head = self._live_head()
                if live_head is not None and not state.reaches(*live_head):
                    raise RestoreRefusedError("ledger behind the live database's head")
                tombstones = state.tombstones()
                merged_head = state.chain.head
            # Step 4: tombstones (keys first, then rows, then blobs).
            conn.execute("BEGIN IMMEDIATE")
            images, users, blob_ids = apply_tombstones(conn, tombstones)
            if row is not None and merged_head[0] >= int(row[2]):
                conn.execute("UPDATE ledger_head SET seq = ?, mac = ? WHERE id = 1", merged_head)
            conn.execute("COMMIT")
            for blob_id in blob_ids:
                (staging / "blobs" / blob_id).unlink(missing_ok=True)
            referenced = {
                str(b)
                for r in conn.execute("SELECT blob_original, blob_prepared, blob_thumb FROM images")
                for b in r
            }
            for path in (staging / "blobs").iterdir():
                if path.name not in referenced:
                    path.unlink()
            # Step 5: verification.
            if tombstoned_remaining(conn, tombstones):
                raise RestoreFailedError("tombstoned data remains")
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RestoreFailedError("integrity check failed")
            # Step 6: re-key e -> c, only now.
            c = self._rekey(conn, e, e_key)
            # Step 7: invariant check, then swap.
            if conn.execute(
                "SELECT COUNT(*) FROM key_store WHERE generation != ?", (c,)
            ).fetchone()[0]:
                raise RestoreFailedError("invariant violated after re-key")
            if conn.execute("SELECT COUNT(*) FROM epoch_keys WHERE epoch < ?", (c,)).fetchone()[0]:
                raise RestoreFailedError("retired epoch rows remain")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()
        self._swap(staging)
        if ledger is not None:
            ledger.load()  # rewrite both live copies to the merged chain
        return {"epoch": e, "current": c, "purged_images": images, "purged_users": users}

    def _live_head(self) -> tuple[int, str] | None:
        path = self.data_dir / DB_FILENAME
        if not path.exists():
            return None
        live = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            row = live.execute("SELECT seq, mac FROM ledger_head WHERE id = 1").fetchone()
        except sqlite3.Error:
            return None
        finally:
            live.close()
        return (int(row[0]), str(row[1])) if row else None

    def _live_epoch_rows(self) -> list[tuple[int, str, bytes, str, float, str]]:
        path = self.data_dir / DB_FILENAME
        if not path.exists():
            return []
        live = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            return [
                (int(r[0]), str(r[1]), bytes(r[2]), str(r[3]), float(r[4]), str(r[5]))
                for r in live.execute(
                    "SELECT epoch, key_ref, wrapped_key, key_check, planned_start, state"
                    " FROM epoch_keys"
                )
            ]
        except sqlite3.Error:
            return []
        finally:
            live.close()

    def _rekey(self, conn: sqlite3.Connection, e: int, e_key: bytes) -> int:
        live = self._live_epoch_rows()
        live_current = next((r[0] for r in live if r[5] == "current"), None)
        c = (
            live_current
            if live_current is not None
            else epochs.epoch_of(self.clock.now(), self.offset)
        )
        c = max(c, e)
        now = self.clock.now()
        if c == e:
            return e
        restored = {
            int(r[0]): (int(r[0]), str(r[1]), bytes(r[2]), str(r[3]), float(r[4]), str(r[5]))
            for r in conn.execute(
                "SELECT epoch, key_ref, wrapped_key, key_check, planned_start, state"
                " FROM epoch_keys"
            )
        }
        source = {r[0]: r for r in live} | {
            k: v for k, v in restored.items() if k not in {r[0] for r in live}
        }
        if c in source:
            _, ref, wrapped, check, _, _ = source[c]
            c_key = self._unwrap_epoch(c, ref, wrapped, check)
            c_row = (c, ref, wrapped, check, epochs.start_of(c, self.offset))
        else:
            destroy = epochs.destroy_at(c, self.offset)
            try:
                version = self.kms.create_version(destroy)
                c_key = aead.new_key()
                wrapped = self.kms.wrap(version, c_key, _epoch_aad(self.env, c, version.encode()))
            except KmsError:
                raise RestoreRefusedError("KMS unreachable") from None
            c_row = (
                c,
                version.encode(),
                wrapped,
                aead.key_check(c_key),
                epochs.start_of(c, self.offset),
            )
        conn.execute("BEGIN IMMEDIATE")
        try:
            for user_key, account in conn.execute(
                "SELECT user_key, account_id FROM users"
            ).fetchall():
                wrapped_user = conn.execute(
                    "SELECT wrapped_key FROM key_store WHERE scope = 'user' AND owner_id = ?"
                    " AND generation = ?",
                    (account, e),
                ).fetchone()
                if wrapped_user is None:
                    continue
                g_e = aead.open_sealed(e_key, bytes(wrapped_user[0]),
                                       kh_full_aad("user", e, user_aad(account, e)))  # fmt: skip
                g_c = aead.new_key()
                conn.execute(
                    "INSERT INTO key_store (scope, owner_id, user_key, wrapped_key, generation,"
                    " epoch, created_at) VALUES ('user', ?, ?, ?, ?, ?, ?)",
                    (account, user_key,
                     aead.seal(c_key, g_c, kh_full_aad("user", c, user_aad(account, c))),
                     c, c, now),
                )  # fmt: skip
                for image_id, wrapped_image in conn.execute(
                    "SELECT owner_id, wrapped_key FROM key_store WHERE scope = 'image'"
                    " AND user_key = ? AND generation = ?",
                    (user_key, e),
                ).fetchall():
                    k_i = aead.open_sealed(
                        g_e, bytes(wrapped_image), image_aad(account, image_id, e)
                    )
                    conn.execute(
                        "INSERT INTO key_store (scope, owner_id, user_key, wrapped_key,"
                        " generation, epoch, created_at) VALUES ('image', ?, ?, ?, ?, ?, ?)",
                        (image_id, user_key, aead.seal(g_c, k_i, image_aad(account, image_id, c)),
                         c, c, now),
                    )  # fmt: skip
            head = conn.execute("SELECT wrapped_mac_key FROM ledger_head WHERE id = 1").fetchone()
            if head is not None:
                mac_key = aead.open_sealed(
                    e_key, bytes(head[0]), kh_full_aad("ledger", e, LEDGER_MAC_AAD)
                )
                conn.execute(
                    "UPDATE ledger_head SET wrapped_mac_key = ?, epoch = ? WHERE id = 1",
                    (aead.seal(c_key, mac_key, kh_full_aad("ledger", c, LEDGER_MAC_AAD)), c),
                )
            conn.execute("DELETE FROM key_store WHERE generation != ?", (c,))
            conn.execute("DELETE FROM epoch_keys")
            rows = [(c_row[0], c_row[1], c_row[2], c_row[3], c_row[4], "current")]
            for epoch, r in sorted(source.items()):
                if epoch > c:
                    rows.append((epoch, r[1], r[2], r[3], r[4], "pool"))
            conn.executemany(
                "INSERT INTO epoch_keys (epoch, key_ref, wrapped_key, key_check, planned_start,"
                " state, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(*r, now) for r in rows],
            )
            conn.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            raise
        return c

    def _swap(self, staging: Path) -> None:
        data = self.data_dir
        new_db = staging / DB_MEMBER
        target = data / DB_FILENAME
        for suffix in ("-wal", "-shm"):
            Path(str(target) + suffix).unlink(missing_ok=True)
        read_gid = self.settings.data_read_gid
        if read_gid is None:
            os.chmod(new_db, 0o600)
        else:  # the key holder's read group, as the bot's Database keeps it
            os.chown(new_db, -1, read_gid)
            os.chmod(new_db, 0o640)
        shutil.move(str(new_db), data / (DB_FILENAME + ".restore"))
        os.replace(data / (DB_FILENAME + ".restore"), target)
        old_blobs = data / "blobs"
        moved = data / "blobs.restore"
        shutil.rmtree(moved, ignore_errors=True)
        new_blobs = data / "blobs.new"
        shutil.rmtree(new_blobs, ignore_errors=True)
        new_blobs.mkdir(mode=0o700)
        for path in (staging / "blobs").iterdir():
            dest = new_blobs / path.name[:2] / path.name[2:4]
            dest.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.move(str(path), dest / path.name)
        if old_blobs.exists():
            os.replace(old_blobs, moved)
        os.replace(new_blobs, old_blobs)
        shutil.rmtree(moved, ignore_errors=True)


def _read_source(
    args: argparse.Namespace, backup_dir: Path, offsite_dir: Path | None, clock: Clock
) -> bytes:
    if args.set:
        return Path(args.set).read_bytes()
    if offsite_dir is None:
        raise RestoreRefusedError("OFFSITE_DIR not configured")
    from image_inspector.storage.offsite import DirectoryOffsite

    return DirectoryOffsite(offsite_dir, clock).get(args.offsite)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="image_inspector.storage.restore")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--set", help="path of a local backup set")
    group.add_argument("--offsite", help="name of an off-site object")
    args = parser.parse_args(argv)
    try:
        settings = load_keyholder_settings()
        clock = clock_from_env(settings.app_env)
        backup_dir = Path(os.environ["BACKUP_DIR"])
        offsite = os.environ.get("OFFSITE_DIR")
        staging = Path(os.environ.get("RESTORE_STAGING_DIR", str(backup_dir / ".staging")))
    except (ConfigError, KeyError) as exc:
        print(f"restore: configuration error ({type(exc).__name__})", file=sys.stderr)
        return EXIT_CONFIG
    from image_inspector.keyholder.server import _make_kms

    restorer = Restorer(
        settings=settings, kms=_make_kms(settings), clock=clock, backup_dir=backup_dir,
        offsite_dir=Path(offsite) if offsite else None,
    )  # fmt: skip
    try:
        with bot_lock(settings.data_dir):
            data = _read_source(args, backup_dir, restorer.offsite_dir, clock)
            result = restorer.restore(data, staging)
    except RestoreRefusedError as exc:
        print(f"restore refused: {exc.message}", file=sys.stderr)
        return EXIT_REFUSED
    except (RestoreFailedError, StorageError, OSError) as exc:
        reason = exc.message if isinstance(exc, StorageError) else type(exc).__name__
        print(f"restore failed: {reason}", file=sys.stderr)
        return EXIT_FAILED
    print(
        f"restored epoch {result['epoch']} into epoch {result['current']}; tombstones applied:"
        f" {result['purged_images']} images, {result['purged_users']} users"
    )
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
