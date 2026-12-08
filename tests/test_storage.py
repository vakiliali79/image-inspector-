"""SQLite storage: privacy schema, settings persistence, retention, delete-my-data."""

import asyncio
import os
import sqlite3
import stat
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from image_inspector.errors import ErrorCode, StorageError
from image_inspector.security.pseudonym import Pseudonymizer
from image_inspector.storage.db import (
    DB_FILENAME,
    AsyncDatabase,
    Database,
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

# The complete, reviewed column set. Any new column must be added here deliberately.
EXPECTED_COLUMNS = {
    "user_settings": {"user_key", "settings_json", "created_day", "last_seen_day"},
    "user_daily_usage": {"user_key", "day", "images", "total_ms", "errors"},
    "events": {"id", "ts", "user_key", "duration_ms", "status", "error_code"},
    "global_daily_stats": {
        "day",
        "images",
        "errors",
        "total_ms",
        "class_counts_json",
        "status_counts_json",
    },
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
    assert set(tables) == set(EXPECTED_COLUMNS)
    for table in tables:
        columns = {r[1]: r[2] for r in conn.execute(f"PRAGMA table_info({table})")}
        assert set(columns) == EXPECTED_COLUMNS[table], table
        assert all(t.upper() in ("TEXT", "INTEGER") for t in columns.values()), table
        for column in columns:
            if (table, column) == ("global_daily_stats", "class_counts_json"):
                continue  # class counts exist only in the identifier-free global aggregate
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
    assert removed == 3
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
        assert await adb.delete_user(KEY_A) == 3
        assert (await adb.prune(RETENTION))["events"] == 0
        await adb.close()

    asyncio.run(body())
