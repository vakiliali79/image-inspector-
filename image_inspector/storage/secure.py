"""Secure storage service: start-up, maintenance and the roll schedule (Plan §7-§8).

Wires the key service, ledger, blob store, vault and backups together. Used by the bot (on
its database thread) and by the P7 tests with real key-holder and KMS processes.

Start-up (before serving anything):

1. register with the key holder and resolve a roll left pending by a crash (the committed
   database state decides);
2. first start: bootstrap the epochs and the ledger; otherwise require the key holder to
   hold the database's current epoch key (else maintenance mode);
3. load and verify the ledger copies (plus the current epoch's backup-set copy); fail closed
   if no valid copy exists while user content does, or if none reaches the recorded head;
4. start-up replay of every tombstone, orphan sweep, invariant check;
5. backup verifier (expires local sets first), pool top-up.
"""

import contextlib
import sqlite3
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, cast

from image_inspector import epochs
from image_inspector.clock import Clock
from image_inspector.errors import StorageError
from image_inspector.keyholder.client import (
    KeyHolderClient,
    KeyHolderRefusedError,
    KeyHolderUnavailableError,
)
from image_inspector.storage.backup import (
    LEDGER_MEMBER,
    BackupManager,
    extract_set,
    read_header,
    set_name,
)
from image_inspector.storage.blobs import BLOBS_DIRNAME, BlobStore
from image_inspector.storage.keys import (
    KeyService,
    KeysUnavailableError,
    RollResult,
    alert,
    set_aad,
)
from image_inspector.storage.ledger import LEDGER_FILENAME, Ledger, LedgerState
from image_inspector.storage.offsite import DirectoryOffsite, OffsiteStore
from image_inspector.storage.vault import DEFAULT_QUOTA_BYTES, ReplayReport, Vault

ROLL_RETRY_SECONDS: Final[float] = 15 * 60.0
HOURLY: Final[float] = 3600.0
ESCALATE_AFTER: Final[float] = 5 * epochs.DAY
ESCALATE_EVERY: Final[float] = 6 * 3600.0


class LedgerFailClosedError(StorageError):
    """No valid ledger copy reaches the recorded head while user content exists."""


@dataclass
class AlertSchedule:
    """First failure, then daily, then every 6 hours from 5 days after ``origin``."""

    kind: str
    escalation_kind: str
    since: float | None = None
    origin: float | None = None
    last: float | None = None
    sent: int = 0

    def fail(self, now: float, origin: float | None = None) -> bool:
        if self.since is None:
            self.since = now
            self.origin = origin if origin is not None else now
        origin_time = self.origin if self.origin is not None else now
        escalated = now - origin_time >= ESCALATE_AFTER
        if self.last is None:
            due = True
        elif escalated:
            due = now - self.last >= ESCALATE_EVERY
        else:
            due = now - self.last >= epochs.DAY
        if due:
            self.last = now
            self.sent += 1
            alert(self.escalation_kind if escalated and self.sent > 1 else self.kind)
        return due

    def ok(self) -> None:
        self.since = self.origin = self.last = None


@dataclass
class StartReport:
    bootstrapped: bool = False
    replay: ReplayReport | None = None
    problems: list[str] = field(default_factory=list)
    broken_ledger_copies: int = 0


@dataclass
class TickReport:
    roll: RollResult | None = None
    roll_failed: bool = False
    backup: str | None = None
    handed_over: bool = False
    purged: int = 0
    deletions: int = 0
    topped_up: int = 0


class _NoLedger:
    """The API process's stand-in for the deletion ledger: it never writes one."""

    def append(self, *_args: object) -> tuple[int, str]:
        raise StorageError("the API process does not purge; the bot does")


@dataclass
class SecureStorage:
    conn: sqlite3.Connection
    clock: Clock
    kh: KeyHolderClient
    data_dir: Path
    backup_dir: Path
    offsite_dir: Path | None
    roll_offset: float
    app_env: str
    quota_bytes: int = DEFAULT_QUOTA_BYTES
    roll_fault: Callable[[str], None] | None = None
    keys: KeyService = field(init=False)
    blobs: BlobStore = field(init=False)
    vault: Vault = field(init=False)
    backups: BackupManager = field(init=False)
    ledger: Ledger | None = None
    offsite: OffsiteStore | None = None
    started: bool = False
    recycle_requested: bool = False
    last_roll_attempt: float | None = None
    last_hourly: float | None = None
    roll_alerts: AlertSchedule = field(
        default_factory=lambda: AlertSchedule("roll_failed", "roll_escalation")
    )
    topup_alerts: AlertSchedule = field(
        default_factory=lambda: AlertSchedule("topup_failed", "roll_escalation")
    )

    def __post_init__(self) -> None:
        self.keys = KeyService(self.conn, self.kh, self.clock, roll_offset=self.roll_offset)
        self.blobs = BlobStore(self.data_dir / BLOBS_DIRNAME)
        if self.offsite_dir is not None:
            self.offsite = DirectoryOffsite(self.offsite_dir, self.clock)
        # The ledger is created at start() once its MAC key is available.
        self.ledger = None

    @property
    def ledger_paths(self) -> list[Path]:
        return [
            self.data_dir / "ledger" / LEDGER_FILENAME,
            self.backup_dir / "ledger" / LEDGER_FILENAME,
        ]

    def _make_vault(self, ledger: Ledger) -> None:
        self.ledger = ledger
        self.vault = Vault(self.conn, self.keys, self.blobs, ledger, self.clock, self.quota_bytes)
        self.backups = BackupManager(
            conn=self.conn, keys=self.keys, ledger=ledger, blobs=self.blobs,
            backup_dir=self.backup_dir, offsite=self.offsite, clock=self.clock,
            roll_offset=self.roll_offset, app_env=self.app_env,
        )  # fmt: skip

    # ------------------------------------------------------------------ start-up

    def has_user_content(self) -> bool:
        return bool(
            self.conn.execute(
                "SELECT EXISTS (SELECT 1 FROM users) OR EXISTS (SELECT 1 FROM images)"
            ).fetchone()[0]
        )

    def start(self) -> StartReport:
        report = StartReport()
        self.blobs.open()
        for d in (self.data_dir / "ledger", self.backup_dir / "ledger"):
            d.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            self.keys.register()
            self.kh.call("roll_confirm")  # resolve a roll left pending by a crash
        except (KeyHolderUnavailableError, KeyHolderRefusedError):
            raise KeysUnavailableError("key holder unavailable") from None
        if self.keys.current_epoch() is None:
            if self.has_user_content():
                raise LedgerFailClosedError("user content without epoch keys")
            self.keys.bootstrap()
            report.bootstrapped = True
            ledger = Ledger(self.ledger_paths, self.keys.ledger_mac_key())
            ledger.initialise()
            ledger.load()
            self._make_vault(ledger)
        else:
            if not self.keys.available():
                with contextlib.suppress(KeyHolderUnavailableError, KeyHolderRefusedError):
                    self.kh.reload()
                if not self.keys.available():
                    raise KeysUnavailableError("current epoch key not held")
            ledger = Ledger(self.ledger_paths, self.keys.ledger_mac_key())
            state = ledger.load(extra=self._current_set_ledger())
            self._check_ledger(state, report)
            self._make_vault(ledger)
            report.replay = self.vault.replay(state.tombstones(), state.chain.head)
        self.backups.open()
        # Every epoch's KMS version is remembered before its row can go, so the verifier
        # can confirm its destruction even for an epoch that never had a backup set.
        self.backups.note_versions()
        report.problems = self.keys.invariant_problems()
        if report.problems:
            alert("invariant_violation")
        self.backups.verify()
        self._top_up()
        self.started = True
        return report

    def attach(self) -> None:
        """Start for the API process (Plan §14.1): no bootstrap, roll, backup, replay or
        ledger write; the bot owns those. Needs the bot to have started storage once and
        the key holder to serve the current epoch. A permanent deletion requested here is
        completed by the bot (``Vault.request_purge``); the API's vault refuses to purge."""
        self.blobs.open()
        try:
            self.keys.register()
        except (KeyHolderUnavailableError, KeyHolderRefusedError):
            raise KeysUnavailableError("key holder unavailable") from None
        if self.keys.current_epoch() is None or not self.keys.available():
            raise KeysUnavailableError("storage not ready")
        self.vault = Vault(
            self.conn, self.keys, self.blobs, cast(Ledger, _NoLedger()), self.clock,
            self.quota_bytes,
        )  # fmt: skip
        self.started = True

    def _check_ledger(self, state: LedgerState, report: StartReport) -> None:
        report.broken_ledger_copies = len(state.broken)
        for _ in state.broken:
            alert("ledger_copy_broken")
        for _ in state.missing:
            alert("ledger_copy_missing")
        content = self.has_user_content()
        head = self.keys.ledger_head()
        if not state.seen and (content or head[0] > 0):
            raise LedgerFailClosedError("no valid ledger copy")
        if not state.reaches(*head):
            alert("ledger_behind_head")
            raise LedgerFailClosedError("ledger behind the recorded head")

    def _current_set_ledger(self) -> list[bytes]:
        """The ledger copy in the current epoch's set (the only set the key holder can open
        without the KMS). Missing or unreadable: nothing."""
        current = self.keys.current_epoch()
        sets_dir = self.backup_dir / "sets"
        if current is None or not sets_dir.exists():
            return []
        for path in sets_dir.glob("*.iibk"):
            with contextlib.suppress(Exception), path.open("rb") as handle:
                header = read_header(handle)
                if header.epoch != current or path.name != set_name(header.set_id):
                    continue
                set_key = self.kh.unwrap(
                    "set", current, set_aad(header.set_id, current), header.wrapped_set_key
                )
                with tempfile.TemporaryDirectory() as tmp:
                    extract_set(handle, header, set_key, Path(tmp))
                    return [(Path(tmp) / LEDGER_MEMBER).read_bytes()]
        return []

    # ------------------------------------------------------------------ maintenance

    def _top_up(self) -> int:
        try:
            added = self.keys.top_up()
        except (KeyHolderUnavailableError, KeyHolderRefusedError):
            added = 0
        pool = self.keys.pool_size()
        if pool < epochs.POOL_SIZE:
            # The shortfall began about (POOL_SIZE - pool) rolls ago: an origin derived from
            # the database, so escalation survives the daily process recycling.
            current = self.keys.current_epoch()
            origin = (
                epochs.start_of(current - (epochs.POOL_SIZE - pool), self.roll_offset)
                if current is not None
                else None
            )
            self.topup_alerts.fail(self.clock.now(), origin)
        else:
            self.topup_alerts.ok()
        return added

    def lifetime_limit(self) -> float | None:
        return self.keys.lifetime_limit()

    def roll_now(self, *, force_incoming: int | None = None) -> RollResult:
        """Phases 1-3 of the roll, then phase 4 (backup, then key-holder hand-over); sets
        ``recycle_requested`` so the process restarts and drops its caches."""
        if self.ledger is None:
            raise StorageError("storage not started")
        self.backups.note_versions()
        result = self.keys.roll(
            self.ledger.chain.tombstones(), force_incoming=force_incoming, fault=self.roll_fault
        )
        if result.outcome == "committed":
            self.recycle_requested = True
            if result.damaged:
                alert("damaged_keys")
        return result

    def tick(self) -> TickReport:
        """One maintenance step (the bot calls it every minute)."""
        report = TickReport()
        now = self.clock.now()
        due = self.keys.roll_due()
        if due is not None and (
            self.last_roll_attempt is None or now - self.last_roll_attempt >= ROLL_RETRY_SECONDS
        ):
            self.last_roll_attempt = now
            current = self.keys.current_epoch()
            try:
                report.roll = self.roll_now()
            except Exception:  # any failure leaves the database in epoch c (F10)
                report.roll_failed = True
                origin = epochs.start_of(current, self.roll_offset) if current is not None else now
                self.roll_alerts.fail(now, origin)
                with contextlib.suppress(Exception):
                    self.keys.clear_cache()
            else:
                if report.roll.outcome == "committed":
                    self.roll_alerts.ok()
                    self.last_roll_attempt = None
                    with contextlib.suppress(StorageError):
                        report.backup = self.backups.take()
                    with contextlib.suppress(KeyHolderUnavailableError, KeyHolderRefusedError):
                        report.handed_over = self.kh.handover()
                    self.last_hourly = None  # run the hourly work after a roll
        # Every tick: purges and "delete all" requested through the API are due at once
        # (both indexed queries; idempotent and resumable).
        with contextlib.suppress(StorageError):
            report.purged = self.vault.auto_purge()
        with contextlib.suppress(StorageError):
            report.deletions = self.vault.complete_deletions()
        if self.last_hourly is None or now - self.last_hourly >= HOURLY:
            self.last_hourly = now
            with contextlib.suppress(Exception):
                self.backups.verify()
            if self.ledger is not None:
                with contextlib.suppress(StorageError, OSError):
                    self.ledger.prune(now - epochs.LEDGER_RETENTION)
            report.topped_up = self._top_up()
            with contextlib.suppress(StorageError):
                self.vault.sweep_orphans()
            with contextlib.suppress(Exception):
                self.kh.call("kms_rotate_if_due")
        return report
