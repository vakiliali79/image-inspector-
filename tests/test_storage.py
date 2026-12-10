"""SQLite storage: privacy schema, settings persistence, retention, delete-my-data."""

import asyncio
import os
import sqlite3
import stat
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from image_inspector.errors import ErrorCode, StorageError
from image_inspector.security.pseudonym import Pseudonymizer
from image_inspector.storage.db import (
    DB_FILENAME,
    AsyncDatabase,
    Database,
    DeletionResult,
    Retention,
    UserSettings,
)

KEY_A = Pseudonymizer(b"k" * 32).user_key(1001)
KEY_B = Pseudonymizer(b"k" * 32).user_key(2002)
RETENTION = Retention(
    events_days=30, usage_days=90, settings_inactive_days=365, global_stats_days=365
)


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, days: int) -> None:
        self.now += timedelta(days=days)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def db(tmp_path: Path, clock: FakeClock) -> Iterator[Database]:
    database = Database(tmp_path / "data" / DB_FILENAME, clock=clock)
    database.open()
    yield database
    database.close()


def _count(db: Database, table: str, user_key: str | None = None) -> int:
    conn = sqlite3.connect(db.path)
    try:
        if user_key is None:
            return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])  # noqa: S608
        sql = f"SELECT COUNT(*) FROM {table} WHERE user_key = ?"  # noqa: S608
        return int(conn.execute(sql, (user_key,)).fetchone()[0])
    finally:
        conn.close()


# ------------------------------------------------------------------ privacy schema

# The aggregate tables hold no content: the complete, reviewed column set.
# Any new column must be added here deliberately.
_AGGREGATE_COST = {
    "input_tokens", "output_tokens", "cost_micro", "cost_unknown",
    "requests", "cost_reserved_micro",  # P8: request-job count and limit reservations
}  # fmt: skip
EXPECTED_COLUMNS = {
    "user_settings": {"user_key", "settings_json", "created_day", "last_seen_day"},
    "user_daily_usage": {"user_key", "day", "images", "total_ms", "errors"} | _AGGREGATE_COST,
    "events": {"id", "ts", "user_key", "duration_ms", "status", "error_code"},
    "global_daily_stats": {
        "day",
        "images",
        "errors",
        "total_ms",
        "class_counts_json",
        "status_counts_json",
    }
    | _AGGREGATE_COST,
}
# Every column that can hold user content (Plan §10): stored only as AES-GCM ciphertext.
ENCRYPTED_COLUMNS = {
    ("extraction_texts", "raw_text"),
    ("correction_results", "corrected_text"),
    ("correction_results", "corrections_json"),
    ("correction_results", "uncertain_json"),
    ("correction_results", "suspicious_json"),
    ("extracted_fields", "raw_value"),
    ("extracted_fields", "normalized_value"),
    ("extracted_fields", "evidence"),
    ("field_versions", "value"),
    ("audit_events", "old_value"),
    ("audit_events", "new_value"),
    ("cards", "card_number"),
    ("accounts", "account_number"),
    ("accounts", "iban"),
    ("epoch_keys", "wrapped_key"),
    ("key_store", "wrapped_key"),
    ("ledger_head", "wrapped_mac_key"),
}
# Reviewed non-content columns whose names contain a forbidden word.
ALLOWED_NAMES = {
    ("global_daily_stats", "class_counts_json"),  # identifier-free global aggregate
    ("images", "original_bytes"),  # sizes only
    ("images", "prepared_bytes"),
    ("images", "thumb_bytes"),
    ("images", "stored_bytes"),
    ("images", "blob_original"),  # random blob ids, not content
    ("images", "blob_prepared"),
    ("images", "blob_thumb"),
    ("extracted_fields", "name"),  # field-name enum, e.g. "amount"
    ("exports", "file_id"),  # P12 export delivery handle, never content
    ("queue_state", "name"),  # P8 queue counter name
}
FORBIDDEN_COLUMN_WORDS = (
    "photo",
    "pixel",
    "thumb",
    "blob",
    "bytes",
    "ocr",
    "text",
    "message",
    "caption",
    "file",
    "name",
    "user_id",
    "telegram",
    "chat",
    "exif",
    "meta",
    "class",
)


def test_schema_has_no_content_or_identifier_columns(db: Database) -> None:
    conn = sqlite3.connect(db.path)
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    assert set(EXPECTED_COLUMNS) <= set(tables)
    for table in EXPECTED_COLUMNS:
        columns = {r[1]: r[2] for r in conn.execute(f"PRAGMA table_info({table})")}
        assert set(columns) == EXPECTED_COLUMNS[table], table
        assert all(t.upper() in ("TEXT", "INTEGER") for t in columns.values()), table
    for table in tables:
        columns = {r[1]: r[2] for r in conn.execute(f"PRAGMA table_info({table})")}
        for column, ctype in columns.items():
            if (table, column) in ENCRYPTED_COLUMNS:
                assert ctype.upper() == "BLOB", (table, column)
                continue
            assert ctype.upper() != "BLOB", (table, column)
            if (table, column) in ALLOWED_NAMES:
                continue
            assert not any(w in column for w in FORBIDDEN_COLUMN_WORDS), (table, column)
    assert "class_counts_json" not in EXPECTED_COLUMNS["events"]
    assert "user_key" not in EXPECTED_COLUMNS["global_daily_stats"]
    conn.close()


def test_raw_user_id_never_stored(db: Database) -> None:
    db.set_settings(KEY_A, UserSettings(detail="full"))
    db.record_job(KEY_A, status="ok", error_code=None, duration_ms=10)
    db.close()
    raw = b"".join(p.read_bytes() for p in db.path.parent.iterdir() if p.is_file())
    assert b"1001" not in raw.replace(KEY_A.encode(), b"")


@pytest.mark.parametrize("bad", ["", "1001", "x" * 64, KEY_A.upper(), KEY_A[:-1]])
def test_invalid_user_keys_rejected(db: Database, bad: str) -> None:
    with pytest.raises(StorageError):
        db.set_settings(bad, UserSettings())


def test_file_permissions(db: Database) -> None:
    assert stat.S_IMODE(os.stat(db.path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(db.path.parent).st_mode) == 0o700


def test_symlinked_database_is_refused(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    target = tmp_path / "elsewhere.db"
    target.touch()
    (tmp_path / "data" / DB_FILENAME).symlink_to(target)
    with pytest.raises(StorageError):
        Database(tmp_path / "data" / DB_FILENAME).open()


# ------------------------------------------------------------------ settings


def test_settings_default_and_persist_across_restart(tmp_path: Path, clock: FakeClock) -> None:
    path = tmp_path / "data" / DB_FILENAME
    first = Database(path, clock=clock)
    first.open()
    assert first.get_settings(KEY_A) == UserSettings()
    wanted = UserSettings(detail="full", attach_txt=True, low_conf_list=False)
    first.set_settings(KEY_A, wanted)
    first.close()
    second = Database(path, clock=clock)
    second.open()
    assert second.get_settings(KEY_A) == wanted
    assert second.get_settings(KEY_B) == UserSettings()
    second.close()


@pytest.mark.parametrize(
    "text", ["", "[]", "{", '{"detail": "huge", "attach_txt": "yes", "low_conf_list": 1}']
)
def test_settings_from_bad_json_fall_back_to_defaults(text: str) -> None:
    assert UserSettings.from_json(text) == UserSettings()


# ------------------------------------------------------------------ counters


def test_record_job_and_stats(db: Database) -> None:
    db.record_job(KEY_A, status="ok", error_code=None, duration_ms=100)
    db.record_job(KEY_A, status="ok", error_code=None, duration_ms=300)
    db.record_job(KEY_A, status="timeout", error_code=ErrorCode.JOB_TIMEOUT, duration_ms=5000)
    db.record_job(KEY_B, status="rejected", error_code=ErrorCode.IMAGE_CORRUPT, duration_ms=5)
    stats = db.user_stats(KEY_A)
    assert (stats.images, stats.errors, stats.total_ms, stats.average_ms) == (2, 1, 400, 200)
    glob = db.global_stats()
    assert (glob.images, glob.errors) == (2, 2)
    assert glob.status_counts == {"ok": 2, "timeout": 1, "rejected": 1}


def test_invalid_status_rejected(db: Database) -> None:
    with pytest.raises(StorageError):
        db.record_job(KEY_A, status="weird", error_code=None, duration_ms=1)  # type: ignore[arg-type]


# ------------------------------------------------------------------ deletion / retention


def test_delete_my_data(db: Database) -> None:
    db.set_settings(KEY_A, UserSettings(detail="full"))
    db.set_settings(KEY_B, UserSettings())
    db.record_job(KEY_A, status="ok", error_code=None, duration_ms=10)
    db.record_job(KEY_B, status="ok", error_code=None, duration_ms=10)
    removed = db.delete_user(KEY_A)
    assert removed == DeletionResult(rows=3, wal_cleared=True)
    for table in ("user_settings", "user_daily_usage", "events"):
        assert _count(db, table, KEY_A) == 0
        assert _count(db, table, KEY_B) == 1
    assert _count(db, "global_daily_stats") == 1  # no identifier, unaffected
    assert db.get_settings(KEY_A) == UserSettings()


def test_retention_pruning_with_fake_clock(db: Database, clock: FakeClock) -> None:
    db.set_settings(KEY_A, UserSettings())
    db.record_job(KEY_A, status="ok", error_code=None, duration_ms=10)
    clock.advance(29)
    assert db.prune(RETENTION) == {
        "events": 0,
        "user_daily_usage": 0,
        "user_settings": 0,
        "global_daily_stats": 0,
        "pre_migration_copies": 0,
        "wal_cleared": 1,
    }
    clock.advance(2)  # day 31: events (30 d) expire
    assert db.prune(RETENTION)["events"] == 1
    assert _count(db, "user_daily_usage") == 1
    clock.advance(60)  # day 91: usage (90 d) expires
    assert db.prune(RETENTION)["user_daily_usage"] == 1
    assert _count(db, "user_settings") == 1
    clock.advance(275)  # day 366 since last seen / since the stats day
    result = db.prune(RETENTION)
    assert result["user_settings"] == 1
    assert result["global_daily_stats"] == 1


def test_activity_keeps_settings_alive(db: Database, clock: FakeClock) -> None:
    db.set_settings(KEY_A, UserSettings(detail="full"))
    clock.advance(300)
    db.get_settings(KEY_A)  # seen again
    clock.advance(300)
    assert db.prune(RETENTION)["user_settings"] == 0
    assert db.get_settings(KEY_A).detail == "full"


def test_newer_schema_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "data" / DB_FILENAME
    path.parent.mkdir(mode=0o700)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA user_version=99")
    conn.close()
    with pytest.raises(StorageError):
        Database(path).open()


def test_async_wrapper(tmp_path: Path, clock: FakeClock) -> None:
    async def body() -> None:
        adb = AsyncDatabase(Database(tmp_path / "d" / DB_FILENAME, clock=clock))
        await adb.open()
        await adb.set_settings(KEY_A, UserSettings(attach_txt=True))
        assert (await adb.get_settings(KEY_A)).attach_txt is True
        await adb.record_job(KEY_A, status="ok", error_code=None, duration_ms=7)
        assert (await adb.user_stats(KEY_A)).images == 1
        assert (await adb.global_stats()).images == 1
        assert await adb.delete_user(KEY_A) == DeletionResult(rows=3, wal_cleared=True)
        assert await adb.checkpoint() is True
        assert (await adb.prune(RETENTION))["events"] == 0
        await adb.close()

    asyncio.run(body())


# ------------------------------------------------------------------ deletion under WAL


def _file_hits(db: Database, needle: bytes) -> dict[str, int]:
    """Occurrences of `needle` in the database, -wal and -shm files (raw bytes)."""
    return {
        p.name: p.read_bytes().count(needle)
        for p in sorted(db.path.parent.iterdir())
        if p.name.startswith(db.path.name)
    }


def _fill(db: Database, key: str) -> None:
    db.set_settings(key, UserSettings(detail="full"))
    for _ in range(3):
        db.record_job(key, status="ok", error_code=None, duration_ms=5)


def test_database_runs_in_wal_mode_with_secure_delete(db: Database) -> None:
    conn = db._db()
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA secure_delete").fetchone()[0] == 1


def test_without_truncate_checkpoint_deleted_rows_survive_in_wal(db: Database) -> None:
    """Negative control: documents why delete_user() must checkpoint with TRUNCATE."""
    _fill(db, KEY_A)
    conn = db._db()
    with db._tx() as tx:
        for table in ("user_settings", "user_daily_usage", "events"):
            tx.execute(f"DELETE FROM {table} WHERE user_key = ?", (KEY_A,))  # noqa: S608
    conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
    hits = _file_hits(db, KEY_A.encode())
    assert hits[DB_FILENAME] == 0  # secure_delete: the main file holds no copy
    assert hits[DB_FILENAME + "-wal"] > 0  # but older page versions are still in the WAL


def test_delete_my_data_leaves_no_copy_in_database_or_wal(db: Database) -> None:
    _fill(db, KEY_A)
    _fill(db, KEY_B)
    assert sum(_file_hits(db, KEY_A.encode()).values()) > 0  # sanity: the key was written
    result = db.delete_user(KEY_A)
    assert result == DeletionResult(rows=5, wal_cleared=True)
    hits = _file_hits(db, KEY_A.encode())
    assert all(count == 0 for count in hits.values()), hits
    assert (db.path.parent / (DB_FILENAME + "-wal")).stat().st_size == 0
    # The other user's data is untouched and still readable.
    assert db.user_stats(KEY_B).images == 3
    assert db.get_settings(KEY_B).detail == "full"


def test_pruning_leaves_no_copy_in_wal(db: Database, clock: FakeClock) -> None:
    _fill(db, KEY_A)
    clock.advance(400)  # beyond every retention period
    result = db.prune(RETENTION)
    assert result["wal_cleared"] == 1
    assert result["user_settings"] == 1
    assert all(count == 0 for count in _file_hits(db, KEY_A.encode()).values())


def test_checkpoint_blocked_by_reader_is_reported_and_retried(db: Database) -> None:
    _fill(db, KEY_A)
    db._db().execute("PRAGMA busy_timeout=50")  # keep the blocked checkpoint short
    reader = sqlite3.connect(db.path)
    try:
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM events").fetchone()  # holds a read snapshot
        result = db.delete_user(KEY_A)
        assert result == DeletionResult(rows=5, wal_cleared=False)
        # The rows are gone for the application...
        assert db.user_stats(KEY_A).images == 0
        # ...but, as documented, older page versions are still in the WAL.
        assert _file_hits(db, KEY_A.encode())[DB_FILENAME + "-wal"] > 0
    finally:
        reader.rollback()
        reader.close()
    assert db.checkpoint() is True  # the hourly maintenance retry
    assert all(count == 0 for count in _file_hits(db, KEY_A.encode()).values())


def test_wal_mode_is_required(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_connect = sqlite3.connect

    class NoWal:
        def __init__(self, conn: sqlite3.Connection) -> None:
            self._conn = conn

        def execute(self, sql: str, params: Any = ()) -> sqlite3.Cursor:
            if sql.startswith("PRAGMA journal_mode"):
                return self._conn.execute("PRAGMA journal_mode")  # stays "delete"
            return self._conn.execute(sql, params)

        def close(self) -> None:
            self._conn.close()

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: NoWal(real_connect(*a, **k)))
    with pytest.raises(StorageError, match="WAL"):
        Database(tmp_path / "d" / DB_FILENAME).open()
