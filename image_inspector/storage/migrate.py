"""Forward-only migration runner (Plan §10; DELIVERY_PLAN P7).

* Migrations are the numbered SQL files in ``storage/migrations`` (``NNNN_name.sql``);
  ``PRAGMA user_version`` records the last one applied.
* All pending migrations are applied in **one transaction** by the bot, which owns the
  schema. A failure rolls everything back and the database stays at its old version.
* Before migrating a database that already has a schema, an automatic **pre-migration
  backup** is written with ``VACUUM INTO`` to the backup directory (0600). Rollback is a
  restore of that file (``OPERATIONS.md``); there are no down-migrations.
* A database newer than this code is refused. Another process (the API, from P11) refuses
  to start on a version mismatch (:func:`require_current`).
"""

import os
import re
import sqlite3
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Final

from image_inspector.errors import StorageError

PRE_MIGRATION_DIRNAME: Final[str] = "pre-migration"
# Pre-migration copies hold the same rows as a backup set; they are kept no longer (6 days).
PRE_MIGRATION_RETENTION_SECONDS: Final[float] = 6 * 86_400.0
_PRE_MIGRATION_RE: Final[re.Pattern[str]] = re.compile(r"pre-migration-v\d+-v\d+-(\d+)\.sqlite3")
_NAME_RE: Final[re.Pattern[str]] = re.compile(r"(\d{4})_[a-z0-9_]+\.sql")


@dataclass(frozen=True, slots=True)
class Migration:
    number: int
    name: str
    sql: str


@dataclass(frozen=True, slots=True)
class MigrationReport:
    from_version: int
    to_version: int
    backup: Path | None


def migrations() -> list[Migration]:
    found: list[Migration] = []
    package = resources.files("image_inspector.storage.migrations")
    for entry in package.iterdir():
        match = _NAME_RE.fullmatch(entry.name)
        if match:
            found.append(Migration(int(match.group(1)), entry.name, entry.read_text("utf-8")))
    found.sort(key=lambda m: m.number)
    if [m.number for m in found] != list(range(1, len(found) + 1)):
        raise StorageError("migration numbering has gaps")
    return found


def target_version() -> int:
    return len(migrations())


def split_statements(sql: str) -> list[str]:
    """Split a script into complete statements (trigger bodies included)."""
    statements: list[str] = []
    buffer = ""
    for line in sql.splitlines(keepends=True):
        stripped = line.strip()
        if not buffer and (not stripped or stripped.startswith("--")):
            continue
        buffer += line
        if sqlite3.complete_statement(buffer):
            statements.append(buffer.strip())
            buffer = ""
    if buffer.strip():
        raise StorageError("incomplete SQL statement in migration")
    return statements


def pre_migration_backup(conn: sqlite3.Connection, backup_dir: Path, version: int,
                         target: int, stamp: int) -> Path:  # fmt: skip
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = backup_dir / f"pre-migration-v{version}-v{target}-{stamp}.sqlite3"
    if path.exists():
        raise StorageError("pre-migration backup already exists")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    os.unlink(path)  # VACUUM INTO needs a non-existent file; the name is now reserved for us
    conn.execute("VACUUM INTO ?", (str(path),))
    os.chmod(path, 0o600)
    return path


def expire_pre_migration(
    directory: Path, now: float, retention: float = PRE_MIGRATION_RETENTION_SECONDS
) -> int:
    """Delete pre-migration copies older than ``retention`` (and unknown files there).

    A copy holds rows that a later delete-all or purge removes from the live database, so it
    must not outlive them longer than a backup set does. The time comes from the file name
    (the runner's stamp, in milliseconds), never from file timestamps.
    """
    if not directory.is_dir():
        return 0
    expired = 0
    for path in directory.iterdir():
        match = _PRE_MIGRATION_RE.fullmatch(path.name)
        if match is None or now >= int(match.group(1)) / 1000 + retention:
            path.unlink(missing_ok=True)
            expired += 1
    return expired


def migrate(conn: sqlite3.Connection, backup_dir: Path, stamp: int) -> MigrationReport:
    """Apply all pending migrations in one transaction (autocommit connection)."""
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    all_migrations = migrations()
    target = len(all_migrations)
    if version > target:
        raise StorageError("database schema is newer than this version")
    if version == target:
        return MigrationReport(version, version, None)
    backup = pre_migration_backup(conn, backup_dir, version, target, stamp) if version else None
    try:
        conn.execute("BEGIN IMMEDIATE")
        for migration in all_migrations[version:]:
            for statement in split_statements(migration.sql):
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {migration.number}")
        conn.execute("COMMIT")
    except sqlite3.Error as exc:
        conn.execute("ROLLBACK")
        raise StorageError(f"migration failed ({type(exc).__name__})") from None
    return MigrationReport(version, target, backup)


def require_current(conn: sqlite3.Connection) -> None:
    """For processes that do not own the schema: refuse any version mismatch."""
    if int(conn.execute("PRAGMA user_version").fetchone()[0]) != target_version():
        raise StorageError("database schema version mismatch")
