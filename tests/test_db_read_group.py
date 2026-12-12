"""The key holder's read access to the bot's database (P15 step 4).

The key holder runs in its own user ID and reads ``epoch_keys`` through a read-only
connection. With ``read_gid`` the bot's database is ``0640`` in that group inside a
``2710`` directory, the ``-wal``/``-shm`` files outlive the bot's connection (a reader
in another user ID cannot create them), and :meth:`Database.close` truncates the WAL.
An unreadable database must never look empty to the key holder.
"""

import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from image_inspector.clock import SystemClock
from image_inspector.errors import StorageError
from image_inspector.keyholder.config import KeyHolderSettings
from image_inspector.keyholder.server import KeyHolder, UnavailableError
from image_inspector.kms.base import KeyManager
from image_inspector.storage.db import DB_FILENAME, Database
from tests.kh_harness import TEST_KMS_CREDENTIAL

READER_UID = 54_321
READER_GID = 54_320
# Root may use any group; anyone else, a group they are in.
GID = READER_GID if os.geteuid() == 0 else os.getgid()


def mode(path: Path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


def wal(path: Path) -> Path:
    return Path(str(path) + "-wal")


def shm(path: Path) -> Path:
    return Path(str(path) + "-shm")


def write_row(db: Database) -> None:
    db.connection.execute(
        "INSERT INTO epoch_keys (epoch, key_ref, wrapped_key, key_check, planned_start,"
        " state, created_at) VALUES (7, 'r', x'00', '" + "c" * 32 + "', 0, 'current', 0)"
    )


def ro_epochs(path: Path) -> list[int]:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return [r[0] for r in conn.execute("SELECT epoch FROM epoch_keys")]
    finally:
        conn.close()


def test_read_group_modes(tmp_path: Path) -> None:
    path = tmp_path / "data" / DB_FILENAME
    db = Database(path, read_gid=GID)
    db.open()
    try:
        assert mode(path.parent) == 0o2710
        assert os.stat(path.parent).st_gid == GID
        for p in (path, wal(path), shm(path)):
            assert mode(p) == 0o640, p
            assert os.stat(p).st_gid == GID
    finally:
        db.close()


def test_wal_files_survive_close_and_wal_is_truncated(tmp_path: Path) -> None:
    path = tmp_path / "data" / DB_FILENAME
    db = Database(path, read_gid=GID)
    db.open()
    write_row(db)
    assert wal(path).stat().st_size > 0
    db.close()
    assert wal(path).exists()
    assert shm(path).exists()
    assert wal(path).stat().st_size == 0  # the deletion guarantee: no old pages left
    assert ro_epochs(path) == [7]


def test_without_read_group_modes_are_private_again(tmp_path: Path) -> None:
    path = tmp_path / "data" / DB_FILENAME
    db = Database(path, read_gid=GID)
    db.open()
    db.close()
    db = Database(path)
    db.open()
    try:
        assert mode(path.parent) == 0o700
        for p in (path, wal(path), shm(path)):
            if p.exists():
                assert mode(p) == 0o600, p
    finally:
        db.close()


@pytest.mark.parametrize("bad", [0, -1, True])
def test_invalid_read_group_is_refused(tmp_path: Path, bad: Any) -> None:
    with pytest.raises(StorageError):
        Database(tmp_path / DB_FILENAME, read_gid=bad)


def test_api_open_keeps_the_read_group(tmp_path: Path) -> None:
    """The API (same user, owner=False) must not take the group's read access away."""
    path = tmp_path / "data" / DB_FILENAME
    bot = Database(path, read_gid=GID)
    bot.open()
    api = Database(path, owner=False, read_gid=GID)
    api.open()
    try:
        assert mode(path) == 0o640
        assert mode(path.parent) == 0o2710
    finally:
        api.close()
        bot.close()


# --------------------------------------------------------------- another user ID

_READER = """
import sqlite3, sys
path = sys.argv[1]
out = []
try:
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    out.append(str([r[0] for r in c.execute("SELECT epoch FROM epoch_keys")]))
    try:
        c.execute("DELETE FROM epoch_keys")
        out.append("wrote")
    except sqlite3.Error:
        out.append("no-write")
    c.close()
except sqlite3.Error as e:
    out.append("error:" + str(e))
for name in sys.argv[2:]:
    try:
        open(name, "rb").close()
        out.append("open")
    except OSError:
        out.append("denied")
print("|".join(out))
"""


@pytest.fixture
def shared_dir() -> Iterator[Path]:
    """A directory another user ID can reach (pytest's tmp_path is private to root)."""
    if os.geteuid() != 0:
        pytest.skip("needs root to run a reader in another user ID")
    root = Path(tempfile.mkdtemp(prefix="ii-readgrp-", dir="/tmp"))
    os.chmod(root, 0o711)  # noqa: S103 - traverse only, the test needs another uid
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


def run_reader(path: Path, *others: Path, groups: list[int]) -> str:
    result = subprocess.run(  # noqa: S603 - fixed interpreter and script
        [sys.executable, "-I", "-c", _READER, str(path), *map(str, others)],
        user=READER_UID, group=READER_UID, extra_groups=groups,
        capture_output=True, text=True, timeout=30, check=False, cwd="/",
    )  # fmt: skip
    return result.stdout.strip()


def test_reader_in_another_uid_reads_but_cannot_write(shared_dir: Path) -> None:
    path = shared_dir / "data" / DB_FILENAME
    db = Database(path, read_gid=READER_GID)
    db.open()
    write_row(db)
    private = path.parent / "private.bin"
    private.write_bytes(b"x")
    os.chmod(private, 0o600)
    # Bot running (rows still in the WAL).
    assert run_reader(path, private, groups=[READER_GID]) == "[7]|no-write|denied"
    db.close()
    # Bot stopped: the reader still works, as -wal/-shm were kept.
    assert run_reader(path, groups=[READER_GID]) == "[7]|no-write"
    # Not in the group: nothing.
    assert run_reader(path, groups=[]).startswith("error:")
    assert ro_epochs(path) == [7]


# --------------------------------------------------------------- key holder reads


def holder(data_dir: Path) -> KeyHolder:
    settings = KeyHolderSettings(
        app_env="test", data_dir=data_dir, keyholder_socket=data_dir / "kh.sock",
        kms_emulator_socket=data_dir / "kms.sock", kms_credential=TEST_KMS_CREDENTIAL,
    )  # fmt: skip
    return KeyHolder(settings=settings, kms=cast(KeyManager, None), clock=SystemClock())


def test_db_rows_empty_only_for_a_fresh_install(tmp_path: Path) -> None:
    kh = holder(tmp_path)
    assert kh.db_rows() == []  # no database yet
    sqlite3.connect(tmp_path / DB_FILENAME).close()  # exists, not yet migrated
    assert kh.db_rows() == []


def test_unreadable_database_fails_closed(tmp_path: Path) -> None:
    (tmp_path / DB_FILENAME).write_bytes(b"not a database" * 100)
    kh = holder(tmp_path)
    with pytest.raises(UnavailableError):
        kh.db_rows()
    with pytest.raises(UnavailableError):
        kh.db_current()
    # A bootstrap must not take an unreadable database for an empty one.
    with pytest.raises(UnavailableError):
        kh.bootstrap()
    assert kh.handover() is False


def test_db_rows_reads_committed_rows(tmp_path: Path) -> None:
    db = Database(tmp_path / DB_FILENAME, read_gid=GID)
    db.open()
    write_row(db)
    try:
        assert [r.epoch for r in holder(tmp_path).db_rows()] == [7]
    finally:
        db.close()


def test_unreachable_database_directory_fails_closed(shared_dir: Path) -> None:
    """Before the bot has given the directory to the read group, the key holder cannot
    even look at the file: unavailable (retried), never "no database"."""
    data = shared_dir / "data"
    db = Database(data / DB_FILENAME)  # 0700: no read group yet
    db.open()
    db.close()
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from tests.test_db_read_group import holder\n"
        "from image_inspector.keyholder.server import UnavailableError\n"
        "try:\n"
        "    holder(Path(sys.argv[1])).db_rows()\n"
        "    print('rows')\n"
        "except UnavailableError:\n"
        "    print('unavailable')\n"
    )
    result = subprocess.run(  # noqa: S603 - fixed interpreter and script
        [sys.executable, "-c", script, str(data)],
        user=READER_UID, group=READER_UID, extra_groups=[READER_GID],
        capture_output=True, text=True, timeout=60, check=False,
        cwd=str(Path(__file__).resolve().parent.parent),
    )  # fmt: skip
    assert result.stdout.strip() == "unavailable", result.stderr[-500:]


@pytest.mark.parametrize("read_gid", [None, GID])
def test_second_open_keeps_the_first_connections_locks(
    tmp_path: Path, read_gid: int | None
) -> None:
    """Opening the database again in the same process (bot and API share a process in
    tests) must not open and close descriptors of existing files: that drops the first
    connection's POSIX locks and once crashed SQLite with SIGBUS on its WAL index."""
    path = tmp_path / "data" / DB_FILENAME
    bot = Database(path, read_gid=read_gid)
    bot.open()
    conn = bot.connection
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("CREATE TABLE t (x BLOB)")
    conn.executemany("INSERT INTO t VALUES (?)", [(os.urandom(512),) for _ in range(5000)])
    api = Database(path, owner=False, read_gid=read_gid)
    api.open()
    conn.executemany("INSERT INTO t VALUES (?)", [(os.urandom(512),) for _ in range(5000)])
    conn.execute("COMMIT")
    assert api.connection.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 10_000
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    api.close()
    bot.close()
