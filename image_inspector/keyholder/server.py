"""The key-holder process (Plan §7.3).

The only place where epoch keys exist in plaintext, and the only runtime holder of the KMS
credential. It serves the bot (and, from P11, the API) over a Unix socket whose peers are
checked by ``SO_PEERCRED`` against the configured user IDs.

Operations: wrap and unwrap under the **current** epoch (during a roll: unwrap under the
retiring and wrap under the incoming epoch), bootstrap and pre-provisioning of the next
5 epochs, the roll protocol (prepare, confirm by reading the committed database state,
abort), status, and KMS maintenance for the verifier. There is **no operation that returns
an epoch key**. Keys are passed only to a successor over an inherited ``socketpair``
during the daily hand-over.

Limits (Plan §7.3, §8.9):

* an epoch key is dropped and refused from ``S_e + 6 days`` on, even while the KMS could
  still unwrap it; it is never loaded again after that time;
* a watchdog thread ends the process (``os._exit``) before ``S_e + 6 days`` of the oldest
  epoch key it has ever held;
* a client process (registered by ``hello``) is refused once the oldest epoch it was
  served passes its hard limit;
* after a committed roll the retiring key is dropped and not passed to the successor;
  after a failed roll the still-current key is.

It reads the database only through a read-only connection: the bot writes ``epoch_keys``
rows that the key holder returns. Nothing here ever logs key material or content.
"""

import argparse
import contextlib
import logging
import os
import signal
import socket
import socketserver
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from image_inspector import epochs
from image_inspector.clock import Clock, clock_from_env
from image_inspector.crypto import aead
from image_inspector.errors import ConfigError, InspectorError
from image_inspector.ipc import IpcError, b64, peer_credentials, recv_msg, send_msg, unb64
from image_inspector.keyholder.arena import HardeningError, KeyArena, harden_process
from image_inspector.keyholder.config import KeyHolderSettings, load_keyholder_settings
from image_inspector.kms.base import (
    KeyManager,
    KmsError,
    KmsRefusedError,
    KmsUnavailableError,
    VersionRef,
)
from image_inspector.log_fields import BoolField, EnumField, IntField
from image_inspector.logging_setup import (
    configure_logging,
    correlation_scope,
    declare_event,
    log_event,
    register_secret,
)

logger = logging.getLogger("image_inspector.keyholder")

DB_FILENAME: Final[str] = "image_inspector.sqlite3"
PURPOSES: Final[frozenset[str]] = frozenset({"user", "ledger", "set"})
EXIT_OK: Final[int] = 0
EXIT_CONFIG: Final[int] = 2
EXIT_HARDENING: Final[int] = 80
EXIT_LIFETIME: Final[int] = 81
EXIT_SUCCESSOR_FAILED: Final[int] = 82
TEST_FAULTS: Final[frozenset[str]] = frozenset({"crash", "bad_check", "takeover"})
_TICK: Final[float] = 0.2
_KMS_RETRY: Final[float] = 30.0
_POST_ROLL_HANDOVER: Final[float] = 3600.0
_DB_ATTEMPTS: Final[int] = 3
_DB_RETRY_DELAY: Final[float] = 0.2


class _NoTableError(Exception):
    """The database exists but has no ``epoch_keys`` table yet (not yet migrated)."""


_ALERTS: Final[frozenset[str]] = frozenset(
    {
        "kms_unreachable",
        "topup_failed",
        "handover_failed",
        "key_expired",
        "lifetime_exit",
        "roll_aborted",
        "peer_refused",
        "client_expired",
        "db_unreadable",
    }
)
declare_event(
    "keyholder_started",
    successor=BoolField(),
    keys=IntField(0, 64),
    locked=BoolField(),
    dontdump=BoolField(),
)
declare_event("keyholder_alert", kind=EnumField(_ALERTS))
declare_event("keyholder_handover", outcome=EnumField({"ok", "failed"}), keys=IntField(0, 64))
declare_event("keyholder_roll", phase=EnumField({"prepare", "committed", "aborted"}))
declare_event("keyholder_stopped", reason=EnumField({"handover", "signal", "lifetime"}))


class RefusedError(InspectorError):
    """A request is not allowed (wrong epoch, expired key, unregistered or expired client)."""


class UnregisteredError(RefusedError):
    """The calling process has not registered (or registered with a predecessor)."""


class UnavailableError(InspectorError):
    """No usable key (KMS unreachable, key missing): the caller enters maintenance."""


@dataclass
class _Held:
    epoch: int
    slot: int
    ref: VersionRef
    check: str
    start: float


@dataclass
class _Client:
    served_oldest: int | None = None


@dataclass
class _Row:
    epoch: int
    ref: str
    wrapped: bytes
    check: str
    start: float
    state: str


@dataclass
class KeyHolder:
    settings: KeyHolderSettings
    kms: KeyManager
    clock: Clock
    arena: KeyArena = field(default_factory=KeyArena)
    keys: dict[int, _Held] = field(default_factory=dict)
    current: int | None = None
    roll: tuple[int, int] | None = None
    oldest_start: float | None = None
    clients: dict[int, _Client] = field(default_factory=dict)
    kms_reachable: bool | None = None
    started: float = 0.0
    last_handover_attempt: float = 0.0
    last_kms_attempt: float = -1e18
    test_fault: str | None = None
    lock: threading.RLock = field(default_factory=threading.RLock)
    server: "socketserver.BaseServer | None" = None
    handed_over: threading.Event = field(default_factory=threading.Event)
    # After a committed roll the bot takes the backup, then asks for the hand-over; if it
    # does not, the hand-over happens by itself at this time (target: within 1 hour).
    handover_due: float | None = None

    # ------------------------------------------------------------------ helpers

    @property
    def offset(self) -> float:
        return self.settings.roll_offset

    @property
    def db_path(self) -> Path:
        return self.settings.data_dir / DB_FILENAME

    def _epoch_aad(self, epoch: int, ref: str) -> bytes:
        return aead.aad("epoch-key", self.settings.app_env, epoch, ref)

    def db_rows(self) -> list[_Row]:
        """Committed ``epoch_keys`` rows, read through a read-only connection.

        Empty only when there is no database yet or it has no ``epoch_keys`` table yet
        (a fresh install). Any other failure to read raises :class:`UnavailableError`:
        an unreadable database must never look empty, or a bootstrap would create a
        second key set over the existing one."""
        try:
            os.stat(self.db_path)
        except FileNotFoundError:
            return []
        except OSError:
            # E.g. the data directory not yet in the read group (the bot applies it).
            log_event(logger, logging.WARNING, "keyholder_alert", kind="db_unreadable")
            raise UnavailableError("database not readable") from None
        rows: list[Any] | None = None
        for attempt in range(_DB_ATTEMPTS):
            try:
                rows = self._read_rows()
                break
            except _NoTableError:
                return []
            except sqlite3.Error:
                if attempt + 1 < _DB_ATTEMPTS:
                    time.sleep(_DB_RETRY_DELAY)
        if rows is None:
            log_event(logger, logging.WARNING, "keyholder_alert", kind="db_unreadable")
            raise UnavailableError("database not readable")
        return [
            _Row(int(r[0]), str(r[1]), bytes(r[2]), str(r[3]), float(r[4]), str(r[5])) for r in rows
        ]

    def _read_rows(self) -> list[Any]:
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=5.0)
        try:
            try:
                return conn.execute(
                    "SELECT epoch, key_ref, wrapped_key, key_check, planned_start, state"
                    " FROM epoch_keys ORDER BY epoch"
                ).fetchall()
            except sqlite3.OperationalError as exc:
                if str(exc).startswith("no such table"):
                    raise _NoTableError from None
                raise
        finally:
            conn.close()

    def db_current(self) -> int | None:
        for row in self.db_rows():
            if row.state == "current":
                return row.epoch
        return None

    def _hold(self, epoch: int, key: bytes, ref: VersionRef, check: str, start: float) -> None:
        if epoch in self.keys:
            return
        self.keys[epoch] = _Held(epoch, self.arena.store(key), ref, check, start)
        if self.oldest_start is None or start < self.oldest_start:
            self.oldest_start = start

    def _drop(self, epoch: int) -> None:
        held = self.keys.pop(epoch, None)
        if held is not None:
            self.arena.drop(held.slot)
        if self.current == epoch:
            self.current = None

    def _key(self, epoch: int) -> bytes:
        held = self.keys.get(epoch)
        if held is None:
            raise UnavailableError("key not held")
        if self.clock.now() >= epochs.hard_limit(epoch, self.offset):
            self._drop(epoch)
            raise RefusedError("key expired")
        return self.arena.load(held.slot)

    def lifetime_limit(self) -> float | None:
        if self.oldest_start is None:
            return None
        return self.oldest_start + epochs.DESTROY_START

    # ------------------------------------------------------------------ loading

    def load_from_db(self) -> None:
        """Load (through the KMS) every committed epoch key not yet held and not expired,
        then adopt the database's current epoch if its key is held."""
        now = self.clock.now()
        self.last_kms_attempt = now
        rows = self.db_rows()
        for row in rows:
            if row.epoch in self.keys or now >= epochs.hard_limit(row.epoch, self.offset):
                continue
            if row.state not in ("current", "pool"):
                continue
            ref = VersionRef.decode(row.ref)
            try:
                key = self.kms.unwrap(ref, row.wrapped, self._epoch_aad(row.epoch, row.ref))
            except KmsUnavailableError:
                self.kms_reachable = False
                log_event(logger, logging.WARNING, "keyholder_alert", kind="kms_unreachable")
                break
            except KmsRefusedError:
                continue  # destroyed or unknown: that epoch is gone
            self.kms_reachable = True
            if aead.key_check(key) != row.check:
                continue
            self._hold(row.epoch, key, ref, row.check, row.start)
        self.adopt_db_current(rows)

    def adopt_db_current(self, rows: list[_Row] | None = None) -> None:
        if self.roll is not None:
            return
        rows = self.db_rows() if rows is None else rows
        db_current = next((r.epoch for r in rows if r.state == "current"), None)
        self.current = db_current if db_current in self.keys else None

    def _create_epoch(self, epoch: int, state: str) -> dict[str, Any]:
        """A new epoch key wrapped by a new KMS version with fixed destruction time."""
        destroy = epochs.destroy_at(epoch, self.offset)
        if self.clock.now() >= destroy:
            raise RefusedError("epoch already past its destruction time")
        ref = self.kms.create_version(destroy)
        key = aead.new_key()
        wrapped = self.kms.wrap(ref, key, self._epoch_aad(epoch, ref.encode()))
        self.kms_reachable = True
        check = aead.key_check(key)
        start = epochs.start_of(epoch, self.offset)
        self._hold(epoch, key, ref, check, start)
        return {
            "epoch": epoch,
            "key_ref": ref.encode(),
            "wrapped_key": b64(wrapped),
            "key_check": check,
            "planned_start": start,
            "state": state,
        }

    # ------------------------------------------------------------------ periodic work

    def tick(self) -> None:
        with self.lock:
            now = self.clock.now()
            for epoch in list(self.keys):
                if now >= epochs.hard_limit(epoch, self.offset):
                    self._drop(epoch)
                    log_event(logger, logging.WARNING, "keyholder_alert", kind="key_expired")
            limit = self.lifetime_limit()
            if limit is not None and now >= limit:
                log_event(logger, logging.WARNING, "keyholder_alert", kind="lifetime_exit")
                log_event(logger, logging.WARNING, "keyholder_stopped", reason="lifetime")
                logging.shutdown()
                os._exit(EXIT_LIFETIME)
            try:
                missing = self.current is None or any(
                    r.epoch not in self.keys and r.state in ("current", "pool")
                    and now < epochs.hard_limit(r.epoch, self.offset)
                    for r in self.db_rows()
                )  # fmt: skip
            except UnavailableError:
                missing = False  # alerted; retried on the next tick
            if missing and now - self.last_kms_attempt >= _KMS_RETRY:
                with contextlib.suppress(KmsError, UnavailableError):
                    self.load_from_db()
            recycle = self.settings.keyholder_recycle_seconds
            retry = self.settings.keyholder_handover_retry_seconds
            due = now - self.started >= recycle and now - self.last_handover_attempt >= retry
            if self.handover_due is not None and now >= self.handover_due:
                due = (
                    due
                    or now - self.last_handover_attempt >= retry
                    or (self.last_handover_attempt < self.handover_due)
                )
        if due and self.roll is None and not self.handed_over.is_set():
            self.handover()

    # ------------------------------------------------------------------ operations

    def status(self, pid: int | None = None) -> dict[str, Any]:
        with self.lock:
            now = self.clock.now()
            available = self.current is not None and self.current in self.keys
            return {
                "ok": True,
                "pid": os.getpid(),
                "current": self.current,
                "held": sorted(self.keys),
                "roll": list(self.roll) if self.roll else None,
                "available": available,
                "kms_reachable": self.kms_reachable,
                "oldest_start": self.oldest_start,
                "lifetime_limit": self.lifetime_limit(),
                "locked": self.arena.locked,
                "dontdump": self.arena.dontdump,
                "now": now,
                "client_registered": pid in self.clients if pid is not None else None,
            }

    def _allowed_epoch(self, op: str, epoch: int) -> None:
        if self.roll is None:
            if epoch != self.current:
                raise RefusedError("epoch not current")
            return
        retiring, incoming = self.roll
        allowed = {retiring, incoming} if op == "unwrap" else {incoming, retiring}
        if epoch not in allowed:
            raise RefusedError("epoch not allowed during roll")

    def crypt(self, pid: int, op: str, msg: dict[str, Any]) -> dict[str, Any]:
        purpose = msg.get("purpose")
        epoch = msg.get("epoch")
        if purpose not in PURPOSES or type(epoch) is not int:
            raise RefusedError("bad request")
        client_aad = unb64(msg.get("aad"))
        data = unb64(msg.get("data"))
        with self.lock:
            client = self.clients.get(pid)
            if client is None:
                raise UnregisteredError("client not registered")
            now = self.clock.now()
            if client.served_oldest is not None and now >= epochs.hard_limit(
                client.served_oldest, self.offset
            ):
                log_event(logger, logging.WARNING, "keyholder_alert", kind="client_expired")
                raise RefusedError("client process exceeded its key lifetime")
            if self.current is None and self.roll is None:
                raise UnavailableError("no current key")
            self._allowed_epoch(op, epoch)
            key = self._key(epoch)
            full_aad = aead.aad("kh", purpose, epoch) + client_aad
            if op == "wrap":
                out = aead.seal(key, data, full_aad)
            else:
                try:
                    out = aead.open_sealed(key, data, full_aad)
                except aead.CryptoError:
                    raise RefusedError("unwrap failed") from None
            if client.served_oldest is None or epoch < client.served_oldest:
                client.served_oldest = epoch
            return {"ok": True, "data": b64(out)}

    def bootstrap(self) -> dict[str, Any]:
        with self.lock:
            if self.db_current() is not None:
                raise RefusedError("already bootstrapped")
            now = self.clock.now()
            first = epochs.epoch_of(now, self.offset)
            rows = [self._create_epoch(first, "current")]
            for epoch in range(first + 1, first + 1 + epochs.POOL_SIZE):
                rows.append(self._create_epoch(epoch, "pool"))
            return {"ok": True, "rows": rows}

    def provision(self) -> dict[str, Any]:
        with self.lock:
            if self.current is None:
                raise UnavailableError("no current key")
            in_db = {r.epoch for r in self.db_rows()}
            rows: list[dict[str, Any]] = []
            try:
                for epoch in range(self.current + 1, self.current + 1 + epochs.POOL_SIZE):
                    if epoch in in_db:
                        continue
                    if epoch in self.keys:
                        rows.append(self._export_row(epoch, "pool"))
                        continue
                    rows.append(self._create_epoch(epoch, "pool"))
            except KmsUnavailableError:
                self.kms_reachable = False
                log_event(logger, logging.WARNING, "keyholder_alert", kind="topup_failed")
            return {"ok": True, "rows": rows}

    def _export_row(self, epoch: int, state: str) -> dict[str, Any]:
        """Re-wrap an already held (not yet persisted) key through the KMS for its row."""
        held = self.keys[epoch]
        wrapped = self.kms.wrap(
            held.ref, self.arena.load(held.slot), self._epoch_aad(epoch, held.ref.encode())
        )
        return {
            "epoch": epoch,
            "key_ref": held.ref.encode(),
            "wrapped_key": b64(wrapped),
            "key_check": held.check,
            "planned_start": held.start,
            "state": state,
        }

    def roll_prepare(self, incoming: object) -> dict[str, Any]:
        with self.lock:
            if type(incoming) is not int:
                raise RefusedError("bad request")
            if self.current is None:
                raise UnavailableError("no current key")
            if self.roll is not None:
                if self.roll == (self.current, incoming):
                    return {"ok": True, "row": None}
                raise RefusedError("another roll is in progress")
            if incoming <= self.current:
                raise RefusedError("incoming epoch must follow the current one")
            now = self.clock.now()
            if now >= epochs.hard_limit(incoming, self.offset):
                raise RefusedError("incoming epoch already expired")
            row = None
            if incoming not in self.keys:
                try:
                    row = self._create_epoch(incoming, "pool")
                except KmsUnavailableError:
                    self.kms_reachable = False
                    raise UnavailableError("incoming key not available") from None
            elif incoming not in {r.epoch for r in self.db_rows()}:
                row = self._export_row(incoming, "pool")
            self.roll = (self.current, incoming)
            log_event(logger, logging.INFO, "keyholder_roll", phase="prepare")
            return {"ok": True, "row": row}

    def roll_confirm(self) -> dict[str, Any]:
        with self.lock:
            if self.roll is None:
                return {"ok": True, "result": "none"}
            retiring, incoming = self.roll
            db_current = self.db_current()
            if db_current == incoming:
                self.roll = None
                self.current = incoming
                self._drop(retiring)  # retired: refused from now on, never handed over
                log_event(logger, logging.INFO, "keyholder_roll", phase="committed")
                result = "committed"
            else:
                self.roll = None
                self.current = retiring if retiring in self.keys else None
                log_event(logger, logging.WARNING, "keyholder_roll", phase="aborted")
                log_event(logger, logging.WARNING, "keyholder_alert", kind="roll_aborted")
                result = "aborted"
        return {"ok": True, "result": result}

    def roll_abort(self) -> dict[str, Any]:
        """Leave the roll state. The committed database state decides, exactly as for a
        confirmation: a roll that did commit is completed, never undone."""
        return self.roll_confirm()

    def kms_status(self, refs: object) -> dict[str, Any]:
        if not isinstance(refs, list) or not all(type(r) is str for r in refs):
            raise RefusedError("bad request")
        out = {}
        for ref in refs:
            status = self.kms.status(VersionRef.decode(ref))
            out[ref] = {"state": status.state, "destroy_at": status.destroy_at}
        self.kms_reachable = True
        return {"ok": True, "states": out}

    def kms_request_destroy(self, refs: object) -> dict[str, Any]:
        if not isinstance(refs, list) or not all(type(r) is str for r in refs):
            raise RefusedError("bad request")
        now = self.clock.now()
        sent = 0
        for text in refs:
            ref = VersionRef.decode(text)
            status = self.kms.status(ref)
            # Only versions already past their fixed destruction start; never earlier.
            if status.destroy_at is not None and status.destroy_at <= now:
                self.kms.request_destroy(ref)
                sent += 1
        return {"ok": True, "sent": sent}

    def kms_rotate_if_due(self) -> dict[str, Any]:
        info = self.kms.info()
        if self.clock.now() - info.current_key_created < epochs.ROTATION_INTERVAL:
            return {"ok": True, "rotated": False, "key_id": info.current_key_id}
        return {"ok": True, "rotated": True, "key_id": self.kms.rotate()}

    def kms_delete_key(self, key_id: object) -> dict[str, Any]:
        if type(key_id) is not str or not key_id:
            raise RefusedError("bad request")
        return {"ok": True, "deleted": self.kms.delete_key_object(key_id)}

    # ------------------------------------------------------------------ hand-over

    def handover(self) -> bool:
        """Start a fresh process and pass it, in memory, exactly the key of the committed
        current epoch plus later pool keys. On success this process stops serving and
        exits; on failure it keeps serving and retries later."""
        with self.lock:
            now = self.clock.now()
            self.last_handover_attempt = now
            if self.roll is not None or self.handed_over.is_set():
                return False
            try:
                rows = self.db_rows()
            except UnavailableError:
                return False  # alerted; retried after the hand-over retry interval
            db_current = next((r.epoch for r in rows if r.state == "current"), None)
            if db_current is None or db_current not in self.keys:
                return False
            passing = [
                self.keys[r.epoch]
                for r in rows
                if r.epoch >= db_current
                and r.epoch in self.keys
                and r.state in ("current", "pool")
                and now < epochs.hard_limit(r.epoch, self.offset)
            ]
            payload = {
                "current": db_current,
                "clients": {str(pid): c.served_oldest for pid, c in self.clients.items()},
                "keys": [
                    {
                        "epoch": h.epoch,
                        "key": b64(self.arena.load(h.slot)),
                        "check": h.check,
                        "ref": h.ref.encode(),
                        "start": h.start,
                    }
                    for h in passing
                ],
            }
            parent, child = socket.socketpair()
            args = [sys.executable, "-m", "image_inspector.keyholder", "--successor-fd",
                    str(child.fileno())]  # fmt: skip
            if self.test_fault is not None and self.settings.app_env == "test":
                args += ["--test-fault", self.test_fault]
            ok = False
            proc: subprocess.Popen[bytes] | None = None
            try:
                proc = subprocess.Popen(  # noqa: S603 - fixed argument list, own interpreter
                    args,
                    pass_fds=(child.fileno(),),
                    stdin=subprocess.DEVNULL,
                    close_fds=True,
                )
                child.close()
                parent.settimeout(30.0)
                send_msg(parent, payload)
                reply = recv_msg(parent)
                ok = reply.get("ok") is True
            except (IpcError, OSError, TimeoutError):
                ok = False
            finally:
                payload["keys"] = []
                parent.close()
                with contextlib.suppress(OSError):
                    child.close()
            if not ok:
                if proc is not None and proc.poll() is None:
                    proc.kill()
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        proc.wait(timeout=5)
                log_event(logger, logging.WARNING, "keyholder_handover", outcome="failed",
                          keys=len(passing))  # fmt: skip
                log_event(logger, logging.WARNING, "keyholder_alert", kind="handover_failed")
                return False
            log_event(logger, logging.INFO, "keyholder_handover", outcome="ok", keys=len(passing))
            self.handover_due = None
            self.handed_over.set()
        if self.server is not None:
            threading.Thread(target=self.server.shutdown, daemon=True).start()
        return True

    # ------------------------------------------------------------------ dispatch

    def dispatch(self, pid: int, msg: dict[str, Any]) -> dict[str, Any]:
        op = msg.get("op")
        if self.handed_over.is_set() and op != "status":
            raise UnavailableError("handed over")
        if op == "hello":
            claimed = msg.get("served_oldest")
            with self.lock:
                previous = self.clients.get(pid)
                oldest = previous.served_oldest if previous is not None else None
                if type(claimed) is int and (oldest is None or claimed < oldest):
                    oldest = claimed
                self.clients[pid] = _Client(served_oldest=oldest)
            return self.status(pid)
        if op == "status":
            return self.status(pid)
        if op in ("wrap", "unwrap"):
            return self.crypt(pid, str(op), msg)
        if op == "bootstrap":
            return self.bootstrap()
        if op == "provision":
            return self.provision()
        if op == "reload":
            with self.lock:
                self.load_from_db()
            return self.status(pid)
        if op == "roll_prepare":
            return self.roll_prepare(msg.get("incoming"))
        if op == "roll_confirm":
            result = self.roll_confirm()
            if result["result"] == "committed":
                with self.lock:
                    self.handover_due = self.clock.now() + _POST_ROLL_HANDOVER
            return result
        if op == "roll_abort":
            return self.roll_abort()
        if op == "handover":
            return {"ok": True, "handed_over": self.handover()}
        if op == "kms_status":
            return self.kms_status(msg.get("refs"))
        if op == "kms_request_destroy":
            return self.kms_request_destroy(msg.get("refs"))
        if op == "kms_rotate_if_due":
            return self.kms_rotate_if_due()
        if op == "kms_delete_key":
            return self.kms_delete_key(msg.get("key_id"))
        if op == "test_fault" and self.settings.app_env == "test":
            fault = msg.get("fault")
            if fault is not None and fault not in TEST_FAULTS:
                raise RefusedError("bad request")
            self.test_fault = fault if isinstance(fault, str) else None
            return {"ok": True}
        raise RefusedError("unknown operation")


class _Handler(socketserver.BaseRequestHandler):
    server: "_Server"

    def handle(self) -> None:
        holder = self.server.holder
        try:
            pid, uid, _ = peer_credentials(self.request)
        except OSError:
            return
        if uid not in holder.settings.allowed_uids:
            log_event(logger, logging.WARNING, "keyholder_alert", kind="peer_refused")
            with contextlib.suppress(IpcError):
                send_msg(self.request, {"ok": False, "error": "forbidden"})
            return
        try:
            msg = recv_msg(self.request)
        except IpcError:
            return
        with correlation_scope():
            try:
                reply = holder.dispatch(pid, msg)
            except UnregisteredError:
                reply = {"ok": False, "error": "unregistered"}
            except RefusedError:
                reply = {"ok": False, "error": "refused"}
            except (UnavailableError, KmsUnavailableError):
                reply = {"ok": False, "error": "unavailable"}
            except (KmsRefusedError, IpcError):
                reply = {"ok": False, "error": "refused"}
            except Exception:
                reply = {"ok": False, "error": "internal"}
        with contextlib.suppress(IpcError):
            send_msg(self.request, reply)


class _Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, path: str, holder: KeyHolder) -> None:
        self.holder = holder
        super().__init__(path, _Handler, bind_and_activate=True)


def _make_kms(settings: KeyHolderSettings) -> KeyManager:
    """The KMS client of the key holder and of the restore tool (one place, one choice)."""
    from image_inspector.kms.emulator import EmulatorKeyManager

    if settings.kms_backend == "openbao" and settings.kms_openbao_socket is not None:
        from image_inspector.kms.openbao import OpenBaoKeyManager

        return OpenBaoKeyManager(
            str(settings.kms_openbao_socket),
            settings.kms_credential.get_secret_value(),
            settings.kms_timeout_seconds,
            clock_from_env(settings.app_env),
            settings.app_env,
        )
    if settings.kms_backend == "emulator" and settings.kms_emulator_socket is not None:
        if settings.app_env == "production":  # also refused by the settings
            raise ConfigError("the production profile refuses the KMS emulator")
        return EmulatorKeyManager(
            str(settings.kms_emulator_socket),
            settings.kms_credential.get_secret_value(),
            settings.kms_timeout_seconds,
        )
    raise ConfigError("no KMS backend available")


def _bind(holder: KeyHolder, path: Path, *, replace: bool) -> _Server:
    """Bind the socket. A successor binds a temporary path and renames it over the
    official one, so clients switch atomically."""
    directory = path.parent
    directory.mkdir(mode=0o750, parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.new")
    with contextlib.suppress(FileNotFoundError):
        tmp.unlink()
    server = _Server(str(tmp), holder)
    os.chmod(tmp, 0o660)
    if not replace:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
    os.replace(tmp, path)
    return server


def _serve(holder: KeyHolder) -> int:
    def ticker() -> None:
        while not holder.handed_over.wait(_TICK):
            try:
                holder.tick()
            except Exception:  # pragma: no cover - defensive; never kill the ticker
                log_event(logger, logging.ERROR, "keyholder_alert", kind="kms_unreachable")

    threading.Thread(target=ticker, daemon=True, name="kh-watchdog").start()
    if holder.server is None:  # pragma: no cover - _bind always sets it first
        raise RuntimeError("key holder has no listening socket")
    holder.server.serve_forever(poll_interval=0.1)
    holder.server.server_close()
    if holder.handed_over.is_set():
        log_event(logger, logging.INFO, "keyholder_stopped", reason="handover")
    else:
        log_event(logger, logging.INFO, "keyholder_stopped", reason="signal")
    return EXIT_OK


def _successor(holder: KeyHolder, fd: int, fault: str | None) -> int:
    channel = socket.socket(fileno=fd)
    try:
        channel.settimeout(30.0)
        payload = recv_msg(channel)
        if fault == "crash":
            os._exit(EXIT_SUCCESSOR_FAILED)
        rows = {r.epoch: r for r in holder.db_rows()}
        received = payload.get("keys")
        if not isinstance(received, list):
            raise IpcError("malformed message")
        for item in received:
            key = unb64(item.get("key"))
            check = str(item.get("check"))
            if fault == "bad_check":
                check = "0" * 32
            epoch = int(item["epoch"])
            row = rows.get(epoch)
            if row is None or aead.key_check(key) != check or row.check != check:
                send_msg(channel, {"ok": False})
                return EXIT_SUCCESSOR_FAILED
            holder._hold(
                epoch, key, VersionRef.decode(str(item["ref"])), check, float(item["start"])
            )
        clients = payload.get("clients")
        if isinstance(clients, dict):
            for pid, oldest in clients.items():
                if str(pid).isdigit() and (oldest is None or type(oldest) is int):
                    holder.clients[int(pid)] = _Client(served_oldest=oldest)
        current = payload.get("current")
        holder.current = current if current in holder.keys else None
        if fault == "takeover":
            send_msg(channel, {"ok": False})
            return EXIT_SUCCESSOR_FAILED
        holder.server = _bind(holder, holder.settings.keyholder_socket, replace=True)
        send_msg(channel, {"ok": True, "pid": os.getpid()})
    except (IpcError, UnavailableError, OSError, ValueError, KeyError, TypeError):
        with contextlib.suppress(IpcError):
            send_msg(channel, {"ok": False})
        return EXIT_SUCCESSOR_FAILED
    finally:
        channel.close()
    log_event(logger, logging.INFO, "keyholder_started", successor=True, keys=len(holder.keys),
              locked=holder.arena.locked, dontdump=holder.arena.dontdump)  # fmt: skip
    return _serve(holder)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="image_inspector.keyholder")
    parser.add_argument("--successor-fd", type=int, default=None)
    parser.add_argument("--test-fault", choices=sorted(TEST_FAULTS), default=None)
    args = parser.parse_args(argv)
    try:
        harden_process()
    except (HardeningError, OSError):
        print("key holder: mandatory process hardening failed", file=sys.stderr)
        return EXIT_HARDENING
    try:
        settings = load_keyholder_settings()
        clock = clock_from_env(settings.app_env)
    except ConfigError as exc:
        print(f"key holder: {exc}", file=sys.stderr)
        for problem in exc.problems:
            print(f"  - {problem}", file=sys.stderr)
        return EXIT_CONFIG
    if args.test_fault is not None and settings.app_env != "test":
        return EXIT_CONFIG
    configure_logging(level=settings.log_level, log_format=settings.log_format)
    register_secret(settings.kms_credential.get_secret_value())
    holder = KeyHolder(settings=settings, kms=_make_kms(settings), clock=clock)
    holder.started = clock.now()
    holder.last_handover_attempt = holder.started
    if args.successor_fd is not None:
        return _successor(holder, args.successor_fd, args.test_fault)
    with contextlib.suppress(KmsError, UnavailableError):
        holder.load_from_db()
    server = _bind(holder, settings.keyholder_socket, replace=False)
    holder.server = server
    log_event(logger, logging.INFO, "keyholder_started", successor=False, keys=len(holder.keys),
              locked=holder.arena.locked, dontdump=holder.arena.dontdump)  # fmt: skip
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
    return _serve(holder)
