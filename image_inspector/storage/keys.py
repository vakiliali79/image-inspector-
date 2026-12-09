"""Bot-side key management (Plan §7.2-§7.3, §8.4).

The bot never sees an epoch key or the KMS credential. Per-user key generations are
wrapped and unwrapped by the key holder under the epoch key; per-image keys are wrapped
locally under the user's generation. Content is encrypted under the per-image key and is
never re-encrypted: the daily roll re-wraps only the small wrapped keys.

Every method runs on the database thread that owns ``conn``.

AADs (all built with :func:`image_inspector.crypto.aead.aad`):

- per-user generation, through the key holder (purpose ``user``):
  ``("user-key", account_id, generation)``;
- per-image key, local: ``("image-key", account_id, image_id, generation)``;
- ledger MAC key, through the key holder (purpose ``ledger``): ``("ledger-mac",)``;
- backup-set key, through the key holder (purpose ``set``): ``("set-key", set_id, epoch)``.
"""

import contextlib
import logging
import secrets
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Final

from image_inspector import epochs
from image_inspector.clock import Clock
from image_inspector.crypto import aead
from image_inspector.errors import StorageError
from image_inspector.ipc import unb64
from image_inspector.keyholder.client import (
    KeyHolderClient,
    KeyHolderRefusedError,
    KeyHolderUnavailableError,
)
from image_inspector.log_fields import EnumField, IntField
from image_inspector.logging_setup import declare_event, log_event

logger = logging.getLogger("image_inspector.storage")

CACHE_TTL_SECONDS: Final[float] = 600.0
LEDGER_MAC_AAD: Final[bytes] = aead.aad("ledger-mac")

declare_event(
    "storage_alert",
    kind=EnumField(
        {
            "roll_failed",
            "roll_escalation",
            "invariant_violation",
            "damaged_keys",
            "topup_failed",
            "ledger_copy_broken",
            "ledger_copy_missing",
            "ledger_behind_head",
            "kms_destroy_pending",
            "stray_backup",
            "offsite_unreachable",
            "backup_failed",
            "lifetime_exit",
        }
    ),
)
declare_event(
    "storage_roll",
    outcome=EnumField({"committed", "failed", "not_due"}),
    users=IntField(0, 10**9),
    image_keys=IntField(0, 10**9),
    skipped=IntField(0, 1000),
)


class KeysUnavailableError(StorageError):
    """No usable key (key holder down, no current epoch key): maintenance mode."""


class RollFault(Exception):  # noqa: N818 - a test-only injected crash, not an error type
    """Raised by a test fault hook to simulate a crash at a roll step."""


def user_aad(account_id: str, generation: int) -> bytes:
    return aead.aad("user-key", account_id, generation)


def image_aad(account_id: str, image_id: str, generation: int) -> bytes:
    return aead.aad("image-key", account_id, image_id, generation)


def set_aad(set_id: str, epoch: int) -> bytes:
    return aead.aad("set-key", set_id, epoch)


def kh_full_aad(purpose: str, epoch: int, client_aad: bytes) -> bytes:
    """The AAD the key holder applies (for the restore tool, which holds ``E_e`` itself)."""
    return aead.aad("kh", purpose, epoch) + client_aad


def _hold_fault(fault: Callable[[str], None] | None, point: str) -> None:
    if fault is not None:
        fault(point)


@dataclass
class _CachedUser:
    account_id: str
    generation: int
    key: bytes
    expires: float


@dataclass
class RollResult:
    outcome: str  # "committed", "not_due", "failed"
    retiring: int | None = None
    incoming: int | None = None
    users: int = 0
    image_keys: int = 0
    purged_images: list[tuple[str, list[str]]] = field(default_factory=list)
    damaged: int = 0


@dataclass
class KeyService:
    conn: sqlite3.Connection
    kh: KeyHolderClient
    clock: Clock
    roll_offset: float = 0.0
    cache_ttl: float = CACHE_TTL_SECONDS
    _users: dict[str, _CachedUser] = field(default_factory=dict)
    oldest_generation: int | None = None
    registered: bool = False

    # ------------------------------------------------------------------ helpers

    def _note_generation(self, generation: int) -> None:
        if self.oldest_generation is None or generation < self.oldest_generation:
            self.oldest_generation = generation

    def lifetime_limit(self) -> float | None:
        """This process must exit before this time (Plan §7.3: ``S_e + 6 days`` of the
        oldest generation it has ever unwrapped)."""
        if self.oldest_generation is None:
            return None
        return epochs.hard_limit(self.oldest_generation, self.roll_offset)

    def check_lifetime(self) -> None:
        """Refuse every key operation once this process is past its lifetime limit, even
        from the cache (the watchdog ends the process within seconds)."""
        limit = self.lifetime_limit()
        if limit is not None and self.clock.now() >= limit:
            self._users.clear()
            raise KeysUnavailableError("process past its key lifetime")

    def _cache_until(self, generation: int) -> float:
        return min(
            self.clock.now() + self.cache_ttl, epochs.hard_limit(generation, self.roll_offset)
        )

    def clear_cache(self) -> None:
        self._users.clear()

    def register(self) -> dict[str, object]:
        self.kh.served_oldest = lambda: self.oldest_generation
        reply = self.kh.hello()
        self.registered = True
        return reply

    def current_epoch(self) -> int | None:
        row = self.conn.execute("SELECT epoch FROM epoch_keys WHERE state = 'current'").fetchone()
        return int(row[0]) if row else None

    def status(self) -> dict[str, object]:
        try:
            return self.kh.status()
        except (KeyHolderUnavailableError, KeyHolderRefusedError):
            return {"ok": False, "available": False}

    def available(self) -> bool:
        """True if the key holder holds the database's current epoch key."""
        current = self.current_epoch()
        if current is None:
            return False
        status = self.status()
        return bool(status.get("available")) and status.get("current") == current

    # ------------------------------------------------------------------ epochs

    def _insert_epoch_rows(self, rows: list[dict[str, object]]) -> int:
        now = self.clock.now()
        inserted = 0
        for r in rows:
            inserted += self.conn.execute(
                "INSERT OR IGNORE INTO epoch_keys"
                " (epoch, key_ref, wrapped_key, key_check, planned_start, state, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    int(r["epoch"]),  # type: ignore[call-overload]
                    str(r["key_ref"]),
                    unb64(r["wrapped_key"]),
                    str(r["key_check"]),
                    float(r["planned_start"]),  # type: ignore[arg-type]
                    str(r["state"]),
                    now,
                ),
            ).rowcount
        return inserted

    def bootstrap(self) -> bool:
        """First start: create the current and pool epochs and the ledger MAC key.
        Returns False if the database already has a current epoch."""
        if self.current_epoch() is not None:
            return False
        if self.conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
            raise StorageError("user data present without epoch keys")
        rows = self.kh.bootstrap()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            self._insert_epoch_rows(rows)
            self.conn.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                self.conn.execute("ROLLBACK")
            raise
        self.kh.reload()
        current = self.current_epoch()
        if current is None:  # pragma: no cover - bootstrap always returns a current row
            raise StorageError("bootstrap produced no current epoch")
        mac_key = aead.new_key()
        wrapped = self.kh.wrap("ledger", current, LEDGER_MAC_AAD, mac_key)
        with self._tx():
            self.conn.execute(
                "INSERT INTO ledger_head (id, seq, mac, wrapped_mac_key, epoch)"
                " VALUES (1, 0, ?, ?, ?)",
                ("0" * 64, wrapped, current),
            )
        return True

    def top_up(self) -> int:
        """Store the pool rows the key holder provisions (Plan §7.3 pre-provisioning)."""
        rows = self.kh.provision()
        if not rows:
            return 0
        with self._tx():
            return self._insert_epoch_rows(rows)

    def pool_size(self) -> int:
        current = self.current_epoch()
        if current is None:
            return 0
        return int(
            self.conn.execute(
                "SELECT COUNT(*) FROM epoch_keys WHERE state = 'pool' AND epoch > ?", (current,)
            ).fetchone()[0]
        )

    @contextlib.contextmanager
    def _tx(self):  # type: ignore[no-untyped-def]
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.conn.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                self.conn.execute("ROLLBACK")
            raise

    # ------------------------------------------------------------------ ledger MAC key

    def ledger_mac_key(self) -> bytes:
        row = self.conn.execute(
            "SELECT wrapped_mac_key, epoch FROM ledger_head WHERE id = 1"
        ).fetchone()
        if row is None:
            raise StorageError("ledger header missing")
        try:
            return self.kh.unwrap("ledger", int(row[1]), LEDGER_MAC_AAD, bytes(row[0]))
        except KeyHolderUnavailableError:
            raise KeysUnavailableError("ledger key unavailable") from None
        except KeyHolderRefusedError:
            raise KeysUnavailableError("ledger key refused") from None

    def ledger_head(self) -> tuple[int, str]:
        row = self.conn.execute("SELECT seq, mac FROM ledger_head WHERE id = 1").fetchone()
        if row is None:
            return 0, "0" * 64
        return int(row[0]), str(row[1])

    # ------------------------------------------------------------------ per-user keys

    def account_id(self, user_key: str) -> str | None:
        row = self.conn.execute(
            "SELECT account_id FROM users WHERE user_key = ?", (user_key,)
        ).fetchone()
        return str(row[0]) if row else None

    def ensure_user(self, user_key: str) -> str:
        """Create the user and its key of the current generation if missing (call inside a
        transaction). Returns the account ID."""
        account = self.account_id(user_key)
        if account is not None:
            return account
        self.check_lifetime()
        current = self.current_epoch()
        if current is None:
            raise KeysUnavailableError("no current epoch")
        account = secrets.token_hex(16)
        key = aead.new_key()
        try:
            wrapped = self.kh.wrap("user", current, user_aad(account, current), key)
        except (KeyHolderUnavailableError, KeyHolderRefusedError):
            raise KeysUnavailableError("user key cannot be created") from None
        now = self.clock.now()
        self.conn.execute(
            "INSERT INTO users (user_key, account_id, created_at) VALUES (?, ?, ?)",
            (user_key, account, now),
        )
        self.conn.execute(
            "INSERT INTO key_store (scope, owner_id, user_key, wrapped_key, generation, epoch,"
            " created_at) VALUES ('user', ?, ?, ?, ?, ?, ?)",
            (account, user_key, wrapped, current, current, now),
        )
        self._note_generation(current)
        self._users[user_key] = _CachedUser(account, current, key, self._cache_until(current))
        return account

    def user_key(self, user_key: str) -> tuple[str, int, bytes]:
        """(account_id, generation, plaintext per-user key) of the current generation."""
        self.check_lifetime()
        cached = self._users.get(user_key)
        current = self.current_epoch()
        if current is None:
            raise KeysUnavailableError("no current epoch")
        if (
            cached is not None
            and cached.expires > self.clock.now()
            and cached.generation == current
        ):
            return cached.account_id, cached.generation, cached.key
        self._users.pop(user_key, None)
        row = self.conn.execute(
            "SELECT u.account_id, k.wrapped_key FROM users u JOIN key_store k"
            " ON k.scope = 'user' AND k.owner_id = u.account_id AND k.user_key = u.user_key"
            " WHERE u.user_key = ? AND k.generation = ?",
            (user_key, current),
        ).fetchone()
        if row is None:
            raise StorageError("user key missing")
        account = str(row[0])
        try:
            key = self.kh.unwrap("user", current, user_aad(account, current), bytes(row[1]))
        except KeyHolderUnavailableError:
            raise KeysUnavailableError("key holder unavailable") from None
        except KeyHolderRefusedError:
            raise StorageError("user key damaged or refused") from None
        self._note_generation(current)
        self._users[user_key] = _CachedUser(account, current, key, self._cache_until(current))
        return account, current, key

    def forget_user(self, user_key: str) -> None:
        self._users.pop(user_key, None)

    # ------------------------------------------------------------------ per-image keys

    def create_image_key(self, user_key: str, image_id: str) -> tuple[str, bytes]:
        """Generate and store (wrapped) a new per-image key; call inside a transaction.
        Returns (account_id, plaintext key)."""
        account, generation, ukey = self.user_key(user_key)
        key = aead.new_key()
        wrapped = aead.seal(ukey, key, image_aad(account, image_id, generation))
        self.conn.execute(
            "INSERT INTO key_store (scope, owner_id, user_key, wrapped_key, generation, epoch,"
            " created_at) VALUES ('image', ?, ?, ?, ?, ?, ?)",
            (image_id, user_key, wrapped, generation, generation, self.clock.now()),
        )
        return account, key

    def image_key(self, user_key: str, image_id: str) -> tuple[str, bytes]:
        account, generation, ukey = self.user_key(user_key)
        row = self.conn.execute(
            "SELECT wrapped_key FROM key_store WHERE scope = 'image' AND owner_id = ?"
            " AND user_key = ? AND generation = ?",
            (image_id, user_key, generation),
        ).fetchone()
        if row is None:
            raise StorageError("image key missing")
        try:
            return account, aead.open_sealed(
                ukey, bytes(row[0]), image_aad(account, image_id, generation)
            )
        except aead.CryptoError:
            raise StorageError("image key damaged") from None

    # ------------------------------------------------------------------ invariant

    def invariant_problems(self) -> list[str]:
        """Content-free descriptions of every violation of the roll invariant (§7.3)."""
        problems: list[str] = []
        current = self.current_epoch()
        if current is None:
            if self.conn.execute("SELECT COUNT(*) FROM key_store").fetchone()[0]:
                problems.append("keys without a current epoch")
            return problems
        if self.conn.execute(
            "SELECT COUNT(*) FROM key_store WHERE generation != ?", (current,)
        ).fetchone()[0]:
            problems.append("wrapped keys of another generation")
        if self.conn.execute(
            "SELECT COUNT(*) FROM epoch_keys WHERE epoch < ?", (current,)
        ).fetchone()[0]:
            problems.append("retired epoch rows")
        head = self.conn.execute("SELECT epoch FROM ledger_head WHERE id = 1").fetchone()
        if head is None or int(head[0]) != current:
            problems.append("ledger key not under the current epoch")
        orphan_images = self.conn.execute(
            "SELECT COUNT(*) FROM images i WHERE NOT EXISTS (SELECT 1 FROM key_store k"
            " WHERE k.scope = 'image' AND k.owner_id = i.id AND k.generation = ?)",
            (current,),
        ).fetchone()[0]
        if orphan_images:
            problems.append("images without a key of the current generation")
        return problems

    # ------------------------------------------------------------------ roll

    def roll_due(self) -> int | None:
        """The incoming epoch if a roll is due now, else None."""
        current = self.current_epoch()
        if current is None:
            return None
        incoming = epochs.epoch_of(self.clock.now(), self.roll_offset)
        return incoming if incoming > current else None

    def roll(
        self,
        tombstones: set[tuple[str, str]],
        *,
        force_incoming: int | None = None,
        fault: Callable[[str], None] | None = None,
    ) -> RollResult:
        """The four-phase roll (Plan §7.3). Phase 4 (backup, hand-over, recycle) is the
        caller's. ``tombstones`` are the ledger's (scope, target) pairs: such keys are purged,
        never re-wrapped. Raises on failure; the database then stays in epoch *c*."""
        current = self.current_epoch()
        if current is None:
            raise KeysUnavailableError("no current epoch")
        incoming = force_incoming if force_incoming is not None else self.roll_due()
        if incoming is None or incoming <= current:
            return RollResult("not_due", current, None)
        # Phase 1: prepare (key holder).
        reply = self.kh.call("roll_prepare", incoming=incoming)
        _hold_fault(fault, "after_prepare")
        row = reply.get("row")
        if isinstance(row, dict):
            with self._tx():
                self._insert_epoch_rows([row])
        _hold_fault(fault, "after_pool_row")
        try:
            result = self._rewrap(current, incoming, tombstones, fault)
        except BaseException:
            # Phase 3 decides from the committed state; a failed transaction aborts the roll.
            with contextlib.suppress(KeyHolderUnavailableError, KeyHolderRefusedError):
                self.kh.call("roll_confirm")
            raise
        _hold_fault(fault, "after_commit")
        # Phase 3: confirm (key holder reads the committed state).
        self.kh.call("roll_confirm")
        self.clear_cache()
        return result

    def _rewrap(
        self,
        current: int,
        incoming: int,
        tombstones: set[tuple[str, str]],
        fault: Callable[[str], None] | None,
    ) -> RollResult:
        result = RollResult("committed", current, incoming)
        now = self.clock.now()
        conn = self.conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            _hold_fault(fault, "begin")
            users = conn.execute(
                "SELECT u.user_key, u.account_id, k.wrapped_key FROM users u LEFT JOIN key_store k"
                " ON k.scope = 'user' AND k.owner_id = u.account_id AND k.generation = ?",
                (current,),
            ).fetchall()
            for index, (user_key, account, wrapped_user) in enumerate(users):
                if ("user", account) in tombstones:
                    continue  # delete-all in the ledger: its rows go with generation c
                if wrapped_user is None:
                    result.damaged += 1
                    continue
                try:
                    g_c = self.kh.unwrap("user", current, user_aad(account, current),
                                         bytes(wrapped_user))  # fmt: skip
                except KeyHolderRefusedError:
                    result.damaged += 1
                    continue
                g_n = aead.new_key()
                wrapped_n = self.kh.wrap("user", incoming, user_aad(account, incoming), g_n)
                conn.execute(
                    "INSERT INTO key_store (scope, owner_id, user_key, wrapped_key, generation,"
                    " epoch, created_at) VALUES ('user', ?, ?, ?, ?, ?, ?)",
                    (account, user_key, wrapped_n, incoming, incoming, now),
                )
                result.users += 1
                for image_id, wrapped_image in conn.execute(
                    "SELECT owner_id, wrapped_key FROM key_store WHERE scope = 'image'"
                    " AND user_key = ? AND generation = ?",
                    (user_key, current),
                ).fetchall():
                    if ("image", image_id) in tombstones:
                        continue  # purged, never re-wrapped
                    try:
                        k_i = aead.open_sealed(
                            g_c, bytes(wrapped_image), image_aad(account, image_id, current)
                        )
                    except aead.CryptoError:
                        result.damaged += 1
                        continue
                    conn.execute(
                        "INSERT INTO key_store (scope, owner_id, user_key, wrapped_key,"
                        " generation, epoch, created_at) VALUES ('image', ?, ?, ?, ?, ?, ?)",
                        (image_id, user_key,
                         aead.seal(g_n, k_i, image_aad(account, image_id, incoming)),
                         incoming, incoming, now),
                    )  # fmt: skip
                    result.image_keys += 1
                if index == 0:
                    _hold_fault(fault, "mid_users")
            # Ledger MAC key: E_c -> E_n.
            head = conn.execute(
                "SELECT wrapped_mac_key, epoch FROM ledger_head WHERE id = 1"
            ).fetchone()
            if head is not None:
                mac_key = self.kh.unwrap("ledger", int(head[1]), LEDGER_MAC_AAD, bytes(head[0]))
                conn.execute(
                    "UPDATE ledger_head SET wrapped_mac_key = ?, epoch = ? WHERE id = 1",
                    (self.kh.wrap("ledger", incoming, LEDGER_MAC_AAD, mac_key), incoming),
                )
            _hold_fault(fault, "after_ledger_key")
            # Every row of another generation goes: generation c, and stale or damaged rows.
            conn.execute("DELETE FROM key_store WHERE generation != ?", (incoming,))
            conn.execute("DELETE FROM epoch_keys WHERE epoch < ?", (incoming,))
            updated = conn.execute(
                "UPDATE epoch_keys SET state = 'current' WHERE epoch = ?", (incoming,)
            ).rowcount
            if updated != 1:
                raise StorageError("incoming epoch row missing")
            _hold_fault(fault, "before_check")
            if self.invariant_problems_except_orphans():
                raise StorageError("roll invariant violated")
            _hold_fault(fault, "before_commit")
            conn.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            raise
        return result

    def invariant_problems_except_orphans(self) -> list[str]:
        return [p for p in self.invariant_problems() if not p.startswith("images without")]


def alert(kind: str) -> None:
    log_event(logger, logging.WARNING, "storage_alert", kind=kind)
