"""Backup sets, the backup inventory and the daily verifier (Plan §8.5).

A set is taken right after the roll commit of epoch *e*: a compact database copy
(``VACUUM INTO``, which leaves out free pages), every live blob and a ledger copy, written as
a tar stream that is encrypted on the fly in 1 MiB chunks with the backup-set key (no
plaintext archive is ever written). The set key is wrapped by ``E_e`` through the key
holder; the header also carries ``E_e`` wrapped by KMS version ``v_e`` (its ``epoch_keys``
row), so a set is self-contained: restoring it needs only ``v_e`` through the KMS.

File layout::

    b"IIBK1\\n" | u32 header length | header JSON | (u32 length | sealed chunk)*

Chunk ``i`` is sealed with ``aad("set-chunk", set_id, epoch, i, last)``; truncation,
reordering or a swapped header fails. Expiry is computed from the epoch (``S_e + 6 days``),
never trusted from the header.
"""

import contextlib
import io
import json
import logging
import os
import secrets
import sqlite3
import tarfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Final

from image_inspector import epochs
from image_inspector.clock import Clock
from image_inspector.crypto import aead
from image_inspector.errors import StorageError
from image_inspector.ipc import b64, unb64
from image_inspector.log_fields import IntField
from image_inspector.logging_setup import declare_event, log_event
from image_inspector.storage.blobs import BlobStore
from image_inspector.storage.keys import KeyService, alert, set_aad
from image_inspector.storage.ledger import Ledger
from image_inspector.storage.migrate import PRE_MIGRATION_DIRNAME, expire_pre_migration
from image_inspector.storage.offsite import OffsiteStore

logger = logging.getLogger("image_inspector.storage")

MAGIC: Final[bytes] = b"IIBK1\n"
SETS_DIRNAME: Final[str] = "sets"
INVENTORY_NAME: Final[str] = "inventory.json"
WORK_DIRNAME: Final[str] = ".work"
CHUNK: Final[int] = 1024 * 1024
_MAX_HEADER: Final[int] = 64 * 1024
DB_MEMBER: Final[str] = "db.sqlite3"
LEDGER_MEMBER: Final[str] = "ledger.db"

declare_event("backup_taken", blobs=IntField(0, 10**9), size=IntField(0, 2**62))
declare_event("backup_expired", count=IntField(0, 10**6))


@dataclass(frozen=True)
class SetHeader:
    set_id: str
    epoch: int
    created: float
    app_env: str
    epoch_key_ref: str
    wrapped_epoch_key: bytes
    epoch_key_check: str
    wrapped_set_key: bytes

    def to_json(self) -> bytes:
        return json.dumps(
            {
                "format": 1,
                "set_id": self.set_id,
                "epoch": self.epoch,
                "created": self.created,
                "app_env": self.app_env,
                "epoch_key_ref": self.epoch_key_ref,
                "wrapped_epoch_key": b64(self.wrapped_epoch_key),
                "epoch_key_check": self.epoch_key_check,
                "wrapped_set_key": b64(self.wrapped_set_key),
            },
            sort_keys=True,
        ).encode("ascii")

    @classmethod
    def parse(cls, data: bytes) -> "SetHeader":
        try:
            obj: Any = json.loads(data)
            if obj["format"] != 1:
                raise ValueError("format")
            return cls(
                str(obj["set_id"]), int(obj["epoch"]), float(obj["created"]),
                str(obj["app_env"]), str(obj["epoch_key_ref"]),
                unb64(obj["wrapped_epoch_key"]), str(obj["epoch_key_check"]),
                unb64(obj["wrapped_set_key"]),
            )  # fmt: skip
        except (ValueError, KeyError, TypeError):
            raise StorageError("backup header malformed") from None


def set_name(set_id: str) -> str:
    return f"{set_id}.iibk"


def _chunk_aad(set_id: str, epoch: int, index: int, last: bool) -> bytes:
    return aead.aad("set-chunk", set_id, epoch, index, int(last))


class _SealingWriter(io.RawIOBase):
    """A write-only stream that seals 1 MiB chunks into ``out``."""

    def __init__(self, out: IO[bytes], key: bytes, set_id: str, epoch: int) -> None:
        self._out = out
        self._key = key
        self._set_id = set_id
        self._epoch = epoch
        self._buf = bytearray()
        self._index = 0
        self.size = 0

    def writable(self) -> bool:
        return True

    def write(self, data: Any) -> int:
        view = bytes(data)
        self._buf += view
        while len(self._buf) > CHUNK:
            self._emit(bytes(self._buf[:CHUNK]), last=False)
            del self._buf[:CHUNK]
        return len(view)

    def _emit(self, plain: bytes, *, last: bool) -> None:
        sealed = aead.seal(
            self._key, plain, _chunk_aad(self._set_id, self._epoch, self._index, last)
        )
        self._out.write(len(sealed).to_bytes(4, "big") + sealed)
        self.size += 4 + len(sealed)
        self._index += 1

    def finish(self) -> None:
        self._emit(bytes(self._buf), last=True)
        self._buf.clear()


def read_header(stream: IO[bytes]) -> SetHeader:
    if stream.read(len(MAGIC)) != MAGIC:
        raise StorageError("not a backup set")
    length = int.from_bytes(stream.read(4), "big")
    if not 0 < length <= _MAX_HEADER:
        raise StorageError("backup header malformed")
    return SetHeader.parse(stream.read(length))


def iter_plain(stream: IO[bytes], header: SetHeader, set_key: bytes) -> Iterator[bytes]:
    """Decrypt the chunks after the header; raises on any tampering or truncation."""
    index = 0
    while True:
        raw = stream.read(4)
        if len(raw) != 4:
            raise StorageError("backup set truncated")
        sealed = stream.read(int.from_bytes(raw, "big"))
        for last in (False, True):
            try:
                plain = aead.open_sealed(
                    set_key, sealed, _chunk_aad(header.set_id, header.epoch, index, last)
                )
            except aead.CryptoError:
                continue
            break
        else:
            raise StorageError("backup set damaged")
        yield plain
        index += 1
        if last:
            if stream.read(1):
                raise StorageError("backup set has trailing data")
            return


class _PlainReader(io.RawIOBase):
    def __init__(self, chunks: Iterator[bytes]) -> None:
        self._chunks = chunks
        self._buf = b""

    def readable(self) -> bool:
        return True

    def readinto(self, target: Any) -> int:
        while not self._buf:
            try:
                self._buf = next(self._chunks)
            except StopIteration:
                return 0
        n = min(len(target), len(self._buf))
        target[:n] = self._buf[:n]
        self._buf = self._buf[n:]
        return n


def extract_set(stream: IO[bytes], header: SetHeader, set_key: bytes, dest: Path) -> None:
    """Decrypt a set into ``dest`` (a staging directory): ``db.sqlite3``, ``ledger.db``,
    ``blobs/<id>``. Only those member names are accepted."""
    reader = io.BufferedReader(_PlainReader(iter_plain(stream, header, set_key)))
    (dest / "blobs").mkdir(mode=0o700, exist_ok=True)
    with tarfile.open(fileobj=reader, mode="r|") as tar:
        for member in tar:
            name = member.name
            ok = member.isfile() and (
                name in (DB_MEMBER, LEDGER_MEMBER)
                or (name.startswith("blobs/") and len(name) == 6 + 32 and name[6:].isalnum())
            )
            if not ok:
                raise StorageError("backup set has an unexpected member")
            handle = tar.extractfile(member)
            if handle is None:  # pragma: no cover - isfile() checked
                raise StorageError("backup member unreadable")
            target = dest / name
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as out:
                while block := handle.read(CHUNK):
                    out.write(block)
    # The final chunk must have been authenticated: drain the reader.
    while reader.read(CHUNK):
        pass


@dataclass
class VerifyReport:
    expired_local: int = 0
    expired_pre_migration: int = 0
    stray: int = 0
    offsite_ok: bool = True
    destroy_requested: int = 0
    destroy_overdue: int = 0
    versions_confirmed: int = 0
    problems: list[str] = field(default_factory=list)


class BackupManager:
    def __init__(
        self,
        *,
        conn: sqlite3.Connection,
        keys: KeyService,
        ledger: Ledger,
        blobs: BlobStore,
        backup_dir: Path,
        offsite: OffsiteStore | None,
        clock: Clock,
        roll_offset: float,
        app_env: str,
    ) -> None:
        self._conn = conn
        self._keys = keys
        self._ledger = ledger
        self._blobs = blobs
        self._dir = backup_dir
        self._offsite = offsite
        self._clock = clock
        self._offset = roll_offset
        self._env = app_env

    @property
    def sets_dir(self) -> Path:
        return self._dir / SETS_DIRNAME

    def open(self) -> None:
        for d in (self._dir, self.sets_dir, self._dir / WORK_DIRNAME):
            d.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(d, 0o700)
        for leftover in (self._dir / WORK_DIRNAME).iterdir():
            leftover.unlink(missing_ok=True)
        for leftover in self.sets_dir.glob("*.tmp"):
            leftover.unlink(missing_ok=True)

    # ------------------------------------------------------------------ inventory

    def inventory(self) -> dict[str, Any]:
        path = self._dir / INVENTORY_NAME
        try:
            data: dict[str, Any] = json.loads(path.read_text(encoding="ascii"))
        except FileNotFoundError:
            data = {}
        except (OSError, ValueError):
            alert("stray_backup")
            data = {}
        data.setdefault("sets", {})
        data.setdefault("versions", {})
        return data

    def _save_inventory(self, data: dict[str, Any]) -> None:
        path = self._dir / INVENTORY_NAME
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            json.dump(data, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)

    def note_versions(self) -> None:
        """Remember every epoch's KMS version, so the verifier can confirm its destruction
        after the ``epoch_keys`` row is gone."""
        data = self.inventory()
        for epoch, ref in self._conn.execute("SELECT epoch, key_ref FROM epoch_keys"):
            data["versions"].setdefault(str(epoch), str(ref))
        self._save_inventory(data)

    # ------------------------------------------------------------------ taking a set

    def take(self) -> str | None:
        """Take the set of the current epoch (one per epoch). None if it exists already."""
        row = self._conn.execute(
            "SELECT epoch, key_ref, wrapped_key, key_check FROM epoch_keys WHERE state = 'current'"
        ).fetchone()
        if row is None:
            raise StorageError("no current epoch")
        epoch = int(row[0])
        self.note_versions()
        data = self.inventory()
        if any(s["epoch"] == epoch for s in data["sets"].values()):
            return None
        expires = epochs.start_of(epoch, self._offset) + epochs.BACKUP_RETENTION
        now = self._clock.now()
        if now >= expires:
            return None
        set_id = secrets.token_hex(16)
        set_key = aead.new_key()
        wrapped_set_key = self._keys.kh.wrap("set", epoch, set_aad(set_id, epoch), set_key)
        header = SetHeader(set_id, epoch, now, self._env, str(row[1]), bytes(row[2]),
                           str(row[3]), wrapped_set_key)  # fmt: skip
        work = self._dir / WORK_DIRNAME / f"db-{set_id}.sqlite3"
        final = self.sets_dir / set_name(set_id)
        tmp = final.with_name(final.name + ".tmp")
        blobs = 0
        try:
            self._conn.execute("VACUUM INTO ?", (str(work),))
            os.chmod(work, 0o600)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as out:
                head = header.to_json()
                out.write(MAGIC + len(head).to_bytes(4, "big") + head)
                writer = _SealingWriter(out, set_key, set_id, epoch)
                with tarfile.open(fileobj=writer, mode="w|", format=tarfile.PAX_FORMAT) as tar:
                    tar.add(work, arcname=DB_MEMBER, recursive=False)
                    ledger_bytes = self._ledger.copy_bytes()
                    info = tarfile.TarInfo(LEDGER_MEMBER)
                    info.size = len(ledger_bytes)
                    tar.addfile(info, io.BytesIO(ledger_bytes))
                    for blob_id in self._blobs.ids():
                        data_bytes = self._blobs.get(blob_id)
                        info = tarfile.TarInfo(f"blobs/{blob_id}")
                        info.size = len(data_bytes)
                        tar.addfile(info, io.BytesIO(data_bytes))
                        blobs += 1
                writer.finish()
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, final)
        except (OSError, sqlite3.Error, tarfile.TarError):
            with contextlib.suppress(OSError):
                tmp.unlink()
            alert("backup_failed")
            raise StorageError("backup failed") from None
        finally:
            with contextlib.suppress(OSError):
                work.unlink()
        locations = ["local"]
        if self._offsite is not None:
            try:
                self._offsite.put(set_name(set_id), final.read_bytes(), expires)
                locations.append("offsite")
            except (StorageError, OSError):
                alert("offsite_unreachable")
        data = self.inventory()
        data["sets"][set_id] = {
            "epoch": epoch, "created": now, "expires_at": expires, "locations": locations,
        }  # fmt: skip
        self._save_inventory(data)
        log_event(logger, logging.INFO, "backup_taken", blobs=blobs, size=final.stat().st_size)
        return set_id

    # ------------------------------------------------------------------ verifier

    def verify(self) -> VerifyReport:
        """Expire local sets, report stray copies, and confirm KMS version destruction."""
        report = VerifyReport()
        now = self._clock.now()
        data = self.inventory()
        for set_id, meta in list(data["sets"].items()):
            if now >= float(meta["expires_at"]):
                (self.sets_dir / set_name(set_id)).unlink(missing_ok=True)
                del data["sets"][set_id]
                report.expired_local += 1
        known = {set_name(s) for s in data["sets"]}
        for path in self.sets_dir.glob("*.iibk"):
            if path.name in known:
                continue
            report.stray += 1
            alert("stray_backup")
            try:
                with path.open("rb") as handle:
                    header = read_header(handle)
                expired = (
                    now >= epochs.start_of(header.epoch, self._offset) + epochs.BACKUP_RETENTION
                )
            except (StorageError, OSError):
                expired = True
            if expired:
                path.unlink(missing_ok=True)
        if self._offsite is not None:
            try:
                for name in self._offsite.list():
                    if name not in known:
                        report.stray += 1
                        alert("stray_backup")
            except (StorageError, OSError):
                report.offsite_ok = False
                alert("offsite_unreachable")
        report.expired_pre_migration = expire_pre_migration(
            self._dir / PRE_MIGRATION_DIRNAME, now, epochs.BACKUP_RETENTION
        )
        self._save_inventory(data)
        if report.expired_local:
            log_event(logger, logging.INFO, "backup_expired", count=report.expired_local)
        self._check_versions(report, now)
        return report

    def _check_versions(self, report: VerifyReport, now: float) -> None:
        data = self.inventory()
        due = {
            epoch: ref
            for epoch, ref in data["versions"].items()
            if now >= epochs.destroy_at(int(epoch), self._offset)
        }
        if not due:
            return
        try:
            states = self._keys.kh.call("kms_status", refs=sorted(due.values()))["states"]
        except StorageError:
            raise
        except Exception:
            report.problems.append("kms status unavailable")
            if any(now >= epochs.destroyed_by(int(e), self._offset) for e in due):
                report.destroy_overdue += 1
                alert("kms_destroy_pending")
            return
        pending: list[str] = []
        for epoch, ref in due.items():
            state = states.get(ref, {}).get("state")
            if state == "destroyed":
                del data["versions"][epoch]
                report.versions_confirmed += 1
                continue
            pending.append(ref)
            if now >= epochs.destroyed_by(int(epoch), self._offset):
                report.destroy_overdue += 1
                alert("kms_destroy_pending")
        self._save_inventory(data)
        if pending:
            with contextlib.suppress(Exception):
                reply = self._keys.kh.call("kms_request_destroy", refs=pending)
                report.destroy_requested += int(reply.get("sent", 0))
