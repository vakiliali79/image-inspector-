"""Pseudonymous, non-content persistent storage in SQLite (ARCHITECTURE §5.2).

Stored: a pseudonymous ``user_key`` (HMAC-SHA256, see ``security/pseudonym.py``), user
settings, counters, days, timestamps, durations, status and error codes. **Never
stored**: image bytes, extracted text, message text or captions, filenames, Telegram file
IDs, metadata, usernames or raw Telegram user IDs. ``events`` has no image class.
A schema test (tests/test_storage.py) enforces this.

The standard-library ``sqlite3`` module is used. :class:`AsyncDatabase` runs every
call on one dedicated thread, so the event loop never blocks on disk I/O and the
connection is only ever used from a single thread.

Deletion guarantee (delete-my-data and retention pruning)
---------------------------------------------------------
The database runs in WAL mode (required; opening fails otherwise). Two mechanisms
together remove deleted rows from the database *files*:

* ``PRAGMA secure_delete=ON``: when a page is changed by a ``DELETE``, the freed cell
  space is overwritten with zeros, so the new page version holds no copy of the row.
* ``PRAGMA wal_checkpoint(TRUNCATE)`` right after the deleting transaction: older
  versions of the changed pages (written by the earlier ``INSERT``/``UPDATE``) live on
  in the ``-wal`` file until it is reset. Without a checkpoint, or with a ``PASSIVE``
  one, they stay readable there (verified by ``tests/test_storage.py``). ``TRUNCATE``
  copies the zeroed pages into the main file and truncates the WAL to zero bytes.

A ``TRUNCATE`` checkpoint cannot complete while another connection holds a read
transaction. The application uses a single connection, so this only happens if an
outside process (for example a backup tool) reads the database. The result then
reports ``wal_cleared=False`` and the hourly maintenance retries the checkpoint until it
succeeds; until then, old copies remain in the ``-wal`` file.

What is **not** guaranteed: the truncated WAL's and freed pages' former disk blocks are
released to the file system, not overwritten, so their bytes may persist in unallocated
blocks, the file-system journal, SSD-internal copies, volume snapshots or backups
(backup rotation is a Phase 8 topic, ARCHITECTURE §5.2). This is file-level deletion,
not forensic erasure.
"""

import asyncio
import contextlib
import json
import os
import sqlite3
import stat
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Final, Literal, TypeVar

from image_inspector.errors import ErrorCode, StorageError
from image_inspector.storage.migrate import (
    PRE_MIGRATION_DIRNAME,
    MigrationReport,
    expire_pre_migration,
    migrate,
    require_current,
    target_version,
)

DB_FILENAME: Final[str] = "image_inspector.sqlite3"
_USER_KEY_LEN: Final[int] = 64

EventStatus = Literal[
    "ok", "rejected", "timeout", "crashed", "memory", "unavailable", "download_failed"
]
EVENT_STATUSES: Final[frozenset[str]] = frozenset(EventStatus.__args__)  # type: ignore[attr-defined]
DetailLevel = Literal["short", "full"]


@dataclass(frozen=True, slots=True)
class UserSettings:
    """Per-user preferences (FR-BOT-03), applied by the Phase 6 report."""

    detail: DetailLevel = "short"
    attach_txt: bool = False
    low_conf_list: bool = True

    def to_json(self) -> str:
        return json.dumps(
            {
                "detail": self.detail,
                "attach_txt": self.attach_txt,
                "low_conf_list": self.low_conf_list,
            },
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, text: str) -> "UserSettings":
        """Parse stored settings; unknown or invalid values fall back to defaults."""
        try:
            data = json.loads(text)
        except ValueError:
            return cls()
        if not isinstance(data, dict):
            return cls()
        default = cls()
        detail = data.get("detail")
        attach = data.get("attach_txt")
        low = data.get("low_conf_list")
        return cls(
            detail=detail if detail in ("short", "full") else default.detail,
            attach_txt=attach if isinstance(attach, bool) else default.attach_txt,
            low_conf_list=low if isinstance(low, bool) else default.low_conf_list,
        )


@dataclass(frozen=True, slots=True)
class DeletionResult:
    rows: int
    wal_cleared: bool  # False: a checkpoint is still pending (see module docstring)


@dataclass(frozen=True, slots=True)
class Retention:
    events_days: int
    usage_days: int
    settings_inactive_days: int
    global_stats_days: int


@dataclass(frozen=True, slots=True)
class UsageStats:
    images: int = 0
    errors: int = 0
    total_ms: int = 0
    days: int = 0

    @property
    def average_ms(self) -> int:
        return self.total_ms // self.images if self.images else 0


@dataclass(frozen=True, slots=True)
class GlobalStats:
    images: int = 0
    errors: int = 0
    total_ms: int = 0
    days: int = 0
    status_counts: dict[str, int] = field(default_factory=dict)
    active_users_with_settings: int = 0

    @property
    def average_ms(self) -> int:
        return self.total_ms // self.images if self.images else 0


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _check_user_key(user_key: str) -> None:
    if (
        not isinstance(user_key, str)
        or len(user_key) != _USER_KEY_LEN
        or any(c not in "0123456789abcdef" for c in user_key)
    ):
        raise StorageError("invalid user key")


class Database:
    """Synchronous storage API. Use :class:`AsyncDatabase` from the event loop."""

    def __init__(
        self,
        path: Path,
        *,
        clock: Callable[[], datetime] = _utc_now,
        backup_dir: Path | None = None,
        owner: bool = True,
        read_gid: int | None = None,
    ) -> None:
        """``owner``: this process owns the schema and migrates it (the bot). The API
        process opens with ``owner=False`` and refuses any version mismatch.

        ``read_gid``: the group of the separate key-holder process, which reads the
        ``epoch_keys`` rows through a read-only connection. With it the data directory
        is ``2710`` (that group may traverse it but not list it), and only the database
        and its ``-wal``/``-shm`` files are ``0640`` in that group; everything else in
        the directory stays private to this user. Without it the directory is ``0700``
        and the database ``0600`` as before. A reader in another user ID needs the
        ``-wal`` and ``-shm`` files to exist (it cannot create them), so in this mode
        the last close does not remove them: :meth:`close` checkpoints and truncates
        the write-ahead log itself instead (the deletion guarantee above is kept)."""
        if read_gid is not None and (isinstance(read_gid, bool) or read_gid <= 0):
            raise StorageError("invalid read group")
        self._path = path
        self._owner = owner
        self._read_gid = read_gid
        self._clock = clock
        self._backup_dir = backup_dir or path.parent / PRE_MIGRATION_DIRNAME
        self._conn: sqlite3.Connection | None = None
        self.migration: MigrationReport | None = None

    @property
    def path(self) -> Path:
        return self._path

    def open(self) -> None:
        directory = self._path.parent
        try:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            st = os.lstat(directory)
            if not stat.S_ISDIR(st.st_mode):
                raise StorageError("data directory is not a directory")
            if st.st_uid != os.geteuid():
                raise StorageError("data directory is owned by another user")
            if self._read_gid is None:
                os.chmod(directory, 0o700)
            else:
                os.chown(directory, -1, self._read_gid)
                os.chmod(directory, 0o2710)  # noqa: S103 - group traverse only, see __init__
            if self._path.is_symlink():
                raise StorageError("database path must not be a symlink")
            if not os.path.lexists(self._path):
                # Only a new file is opened here: closing a descriptor of an existing
                # database would drop the POSIX locks of other connections in this process.
                fd = os.open(self._path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                os.close(fd)
            self._set_file_modes()
            conn = sqlite3.connect(self._path, isolation_level=None, check_same_thread=True)
            if self._read_gid is not None:
                conn.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
        except StorageError:
            raise
        except (OSError, sqlite3.Error) as exc:
            raise StorageError(f"cannot open database ({type(exc).__name__})") from None
        try:
            mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if str(mode).lower() != "wal":
                # The deletion guarantee above is written for WAL mode only.
                raise StorageError("database could not be switched to WAL mode")
            # FULL: a purge or roll that reports success survives a power loss (Plan §8.3).
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA secure_delete=ON")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            if self._owner:
                stamp = int(self._clock().timestamp() * 1000)
                self.migration = migrate(conn, self._backup_dir, stamp)
            else:
                require_current(conn)
            if self._read_gid is not None:
                # Make sure -wal and -shm exist, in the reader's group, before a reader
                # comes: it cannot create them in a directory it may not write.
                conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
                self._set_file_modes()
        except StorageError:
            conn.close()
            raise
        except (OSError, sqlite3.Error) as exc:
            conn.close()
            raise StorageError(f"cannot initialise database ({type(exc).__name__})") from None
        self._conn = conn

    def _set_file_modes(self) -> None:
        """``0600`` (or ``0640`` in the read group) on the database and its WAL files.

        By path, never through a new file descriptor: closing any descriptor of a file
        releases every POSIX lock this process holds on it, including SQLite's locks of
        another open connection (which would then corrupt the shared-memory index)."""
        for suffix in ("", "-wal", "-shm"):
            path = Path(str(self._path) + suffix)
            try:
                st = os.lstat(path)
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(st.st_mode):
                raise StorageError("database file is not a regular file")
            if self._read_gid is None:
                os.chmod(path, 0o600)
            else:
                os.chown(path, -1, self._read_gid, follow_symlinks=False)
                os.chmod(path, 0o640)

    @property
    def connection(self) -> sqlite3.Connection:
        """The single connection, for the secure store on the same thread."""
        return self._db()

    @property
    def schema_version(self) -> int:
        return target_version()

    def close(self) -> None:
        if self._conn is not None:
            if self._read_gid is not None:
                # The close keeps the WAL file (see __init__): empty it here. A busy
                # result (a reader holds a snapshot) leaves it for the next writer.
                with contextlib.suppress(sqlite3.Error):
                    self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self._conn.close()
            self._conn = None

    # ------------------------------------------------------------------ helpers

    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            raise StorageError("database is not open")
        return self._conn

    def _today(self) -> date:
        return self._clock().astimezone(UTC).date()

    def _day(self, offset_days: int = 0) -> str:
        return (self._today() - timedelta(days=offset_days)).isoformat()

    @contextlib.contextmanager
    def _tx(self):  # type: ignore[no-untyped-def]
        conn = self._db()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except sqlite3.Error as exc:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            raise StorageError(f"database operation failed ({type(exc).__name__})") from None
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            raise

    # ------------------------------------------------------------------ settings

    def get_settings(self, user_key: str) -> UserSettings:
        """Return the user's settings (defaults if none are stored)."""
        _check_user_key(user_key)
        with self._tx() as conn:
            row = conn.execute(
                "SELECT settings_json FROM user_settings WHERE user_key = ?", (user_key,)
            ).fetchone()
            if row is None:
                return UserSettings()
            conn.execute(
                "UPDATE user_settings SET last_seen_day = ? WHERE user_key = ?",
                (self._day(), user_key),
            )
        return UserSettings.from_json(row[0])

    def set_settings(self, user_key: str, settings: UserSettings) -> None:
        _check_user_key(user_key)
        today = self._day()
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO user_settings (user_key, settings_json, created_day, last_seen_day)"
                " VALUES (?, ?, ?, ?)"
                " ON CONFLICT(user_key) DO UPDATE SET"
                " settings_json = excluded.settings_json, last_seen_day = excluded.last_seen_day",
                (user_key, settings.to_json(), today, today),
            )

    # ------------------------------------------------------------------ usage

    def record_job(
        self,
        user_key: str,
        *,
        status: EventStatus,
        error_code: ErrorCode | None,
        duration_ms: int,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cost_micro: int = 0,
        cost_unknown: int = 0,
        requests: int = 0,
        cost_reserved_micro: int = 0,
    ) -> None:
        """Record one finished job in the per-user counters, events and global stats.
        Tokens and cost are totals of the job's requests whose usage was reported;
        ``cost_unknown`` counts requests whose usage or price was unknown (never 0 cost)."""
        tokens = (
            max(0, int(input_tokens)), max(0, int(output_tokens)), max(0, int(cost_micro)),
            max(0, int(cost_unknown)), max(0, int(requests)), max(0, int(cost_reserved_micro)),
        )  # fmt: skip
        _check_user_key(user_key)
        if status not in EVENT_STATUSES:
            raise StorageError("invalid event status")
        if error_code is not None and not isinstance(error_code, ErrorCode):
            raise StorageError("invalid error code")
        duration_ms = max(0, min(int(duration_ms), 86_400_000))
        ok = status == "ok"
        today = self._day()
        now_ts = int(self._clock().timestamp())
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO user_daily_usage (user_key, day, images, total_ms, errors,"
                " input_tokens, output_tokens, cost_micro, cost_unknown, requests,"
                " cost_reserved_micro) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(user_key, day) DO UPDATE SET"
                " images = images + excluded.images, total_ms = total_ms + excluded.total_ms,"
                " errors = errors + excluded.errors,"
                " input_tokens = input_tokens + excluded.input_tokens,"
                " output_tokens = output_tokens + excluded.output_tokens,"
                " cost_micro = cost_micro + excluded.cost_micro,"
                " cost_unknown = cost_unknown + excluded.cost_unknown,"
                " requests = requests + excluded.requests,"
                " cost_reserved_micro = cost_reserved_micro + excluded.cost_reserved_micro",
                (user_key, today, int(ok), duration_ms if ok else 0, int(not ok), *tokens),
            )
            conn.execute(
                "INSERT INTO events (ts, user_key, duration_ms, status, error_code)"
                " VALUES (?, ?, ?, ?, ?)",
                (now_ts, user_key, duration_ms, status, error_code.value if error_code else None),
            )
            row = conn.execute(
                "SELECT status_counts_json FROM global_daily_stats WHERE day = ?", (today,)
            ).fetchone()
            counts = _load_counts(row[0]) if row else {}
            counts[status] = counts.get(status, 0) + 1
            conn.execute(
                "INSERT INTO global_daily_stats (day, images, errors, total_ms, status_counts_json,"
                " input_tokens, output_tokens, cost_micro, cost_unknown, requests,"
                " cost_reserved_micro) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(day) DO UPDATE SET"
                " images = images + excluded.images, errors = errors + excluded.errors,"
                " total_ms = total_ms + excluded.total_ms,"
                " status_counts_json = excluded.status_counts_json,"
                " input_tokens = input_tokens + excluded.input_tokens,"
                " output_tokens = output_tokens + excluded.output_tokens,"
                " cost_micro = cost_micro + excluded.cost_micro,"
                " cost_unknown = cost_unknown + excluded.cost_unknown,"
                " requests = requests + excluded.requests,"
                " cost_reserved_micro = cost_reserved_micro + excluded.cost_reserved_micro",
                (today, int(ok), int(not ok), duration_ms if ok else 0, json.dumps(counts),
                 *tokens),
            )  # fmt: skip

    def usage_window(self, user_key: str | None, first_day: str, last_day: str) -> tuple[int, int]:
        """(requests, cost for limits) between two ISO days inclusive, for one user or, with
        ``user_key=None``, globally. The cost includes reservations of unknown usage."""
        if user_key is not None:
            _check_user_key(user_key)
        with self._tx() as conn:
            if user_key is None:
                row = conn.execute(
                    "SELECT COALESCE(SUM(requests),0), COALESCE(SUM(cost_micro),0)"
                    " + COALESCE(SUM(cost_reserved_micro),0) FROM global_daily_stats"
                    " WHERE day BETWEEN ? AND ?",
                    (first_day, last_day),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT COALESCE(SUM(requests),0), COALESCE(SUM(cost_micro),0)"
                    " + COALESCE(SUM(cost_reserved_micro),0) FROM user_daily_usage"
                    " WHERE user_key = ? AND day BETWEEN ? AND ?",
                    (user_key, first_day, last_day),
                ).fetchone()
        return int(row[0]), int(row[1])

    def today(self) -> date:
        return self._today()

    def user_stats(self, user_key: str) -> UsageStats:
        """The user's counters within the retention window (all rows still stored)."""
        _check_user_key(user_key)
        with self._tx() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(images),0), COALESCE(SUM(errors),0),"
                " COALESCE(SUM(total_ms),0), COUNT(*) FROM user_daily_usage WHERE user_key = ?",
                (user_key,),
            ).fetchone()
        return UsageStats(int(row[0]), int(row[1]), int(row[2]), int(row[3]))

    def global_stats(self) -> GlobalStats:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(images),0), COALESCE(SUM(errors),0),"
                " COALESCE(SUM(total_ms),0), COUNT(*) FROM global_daily_stats"
            ).fetchone()
            counts: dict[str, int] = {}
            for (text,) in conn.execute("SELECT status_counts_json FROM global_daily_stats"):
                for key, value in _load_counts(text).items():
                    counts[key] = counts.get(key, 0) + value
            users = conn.execute("SELECT COUNT(*) FROM user_settings").fetchone()[0]
        return GlobalStats(int(row[0]), int(row[1]), int(row[2]), int(row[3]), counts, int(users))

    # ------------------------------------------------------------------ deletion

    def checkpoint(self) -> bool:
        """Run ``wal_checkpoint(TRUNCATE)``. True if the WAL is now empty (0 frames).

        False if a reader in another connection blocked it (after ``busy_timeout``); old
        page versions then remain in the ``-wal`` file until a later checkpoint succeeds.
        """
        conn = self._db()
        try:
            busy, log_frames, _ = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        except sqlite3.Error as exc:
            raise StorageError(f"database checkpoint failed ({type(exc).__name__})") from None
        return int(busy) == 0 and int(log_frames) == 0

    def delete_user(self, user_key: str) -> DeletionResult:
        """Delete the user's settings, daily usage and events (FR-ADM-04), then clear the
        WAL so that no older page version keeps a copy (see the module docstring)."""
        _check_user_key(user_key)
        with self._tx() as conn:
            removed = 0
            for table in ("user_settings", "user_daily_usage", "events"):
                removed += conn.execute(
                    f"DELETE FROM {table} WHERE user_key = ?",  # noqa: S608 - fixed table names
                    (user_key,),
                ).rowcount
        return DeletionResult(rows=removed, wal_cleared=self.checkpoint())

    def prune(self, retention: Retention) -> dict[str, int]:
        """Delete rows older than the configured retention (FR-ADM-03)."""
        now_ts = int(self._clock().timestamp())
        events_cutoff = now_ts - retention.events_days * 86_400
        with self._tx() as conn:
            result = {
                "events": conn.execute(
                    "DELETE FROM events WHERE ts < ?", (events_cutoff,)
                ).rowcount,
                "user_daily_usage": conn.execute(
                    "DELETE FROM user_daily_usage WHERE day < ?", (self._day(retention.usage_days),)
                ).rowcount,
                "user_settings": conn.execute(
                    "DELETE FROM user_settings WHERE last_seen_day < ?",
                    (self._day(retention.settings_inactive_days),),
                ).rowcount,
                "global_daily_stats": conn.execute(
                    "DELETE FROM global_daily_stats WHERE day < ?",
                    (self._day(retention.global_stats_days),),
                ).rowcount,
            }
        # Pre-migration copies hold rows deleted since; they go after 6 days, like backups.
        result["pre_migration_copies"] = expire_pre_migration(
            self._backup_dir, self._clock().timestamp()
        )
        # Pruned rows must not survive in the WAL either. Also retries a checkpoint that
        # an earlier delete_user() could not complete.
        result["wal_cleared"] = int(self.checkpoint())
        return result


def _load_counts(text: str) -> dict[str, int]:
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if k in EVENT_STATUSES and type(v) is int and v >= 0}


T = TypeVar("T")


class AsyncDatabase:
    """Runs a :class:`Database` on one dedicated thread."""

    def __init__(self, database: Database) -> None:
        self._db = database
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sqlite")

    @property
    def sync(self) -> Database:
        return self._db

    async def _call(self, func: Callable[..., T], *args: object, **kwargs: object) -> T:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, lambda: func(*args, **kwargs))

    async def open(self) -> None:
        await self._call(self._db.open)

    async def close(self) -> None:
        await self._call(self._db.close)
        self._executor.shutdown(wait=True)

    async def get_settings(self, user_key: str) -> UserSettings:
        return await self._call(self._db.get_settings, user_key)

    async def set_settings(self, user_key: str, settings: UserSettings) -> None:
        await self._call(self._db.set_settings, user_key, settings)

    async def record_job(
        self,
        user_key: str,
        *,
        status: EventStatus,
        error_code: ErrorCode | None,
        duration_ms: int,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cost_micro: int = 0,
        cost_unknown: int = 0,
        requests: int = 0,
        cost_reserved_micro: int = 0,
    ) -> None:
        await self._call(
            self._db.record_job,
            user_key,
            status=status,
            error_code=error_code,
            duration_ms=duration_ms,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_micro=cost_micro,
            cost_unknown=cost_unknown,
            requests=requests,
            cost_reserved_micro=cost_reserved_micro,
        )

    async def usage_window(
        self, user_key: str | None, first_day: str, last_day: str
    ) -> tuple[int, int]:
        return await self._call(self._db.usage_window, user_key, first_day, last_day)

    async def today(self) -> date:
        return await self._call(self._db.today)

    async def run(self, func: Callable[..., T], *args: object, **kwargs: object) -> T:
        """Run ``func`` on the database thread (the secure store shares the connection)."""
        return await self._call(func, *args, **kwargs)

    async def user_stats(self, user_key: str) -> UsageStats:
        return await self._call(self._db.user_stats, user_key)

    async def global_stats(self) -> GlobalStats:
        return await self._call(self._db.global_stats)

    async def delete_user(self, user_key: str) -> DeletionResult:
        return await self._call(self._db.delete_user, user_key)

    async def checkpoint(self) -> bool:
        return await self._call(self._db.checkpoint)

    async def prune(self, retention: Retention) -> dict[str, int]:
        return await self._call(self._db.prune, retention)
