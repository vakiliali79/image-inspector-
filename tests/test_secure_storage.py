"""P7 secure storage with real key-holder and KMS-emulator processes (Plan §7, §8).

Covers encryption at rest, per-user isolation, raw-text immutability, Recently Deleted,
the purge sequence and its crash points, the deletion ledger (fail closed), quota,
migrations, backups, backup expiry and restore without resurrection.
"""

import contextlib
import json
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from image_inspector import epochs
from image_inspector.errors import StorageError
from image_inspector.kms.base import KmsRefusedError, VersionRef
from image_inspector.kms.emulator import EmulatorKeyManager
from image_inspector.storage import migrate as migrate_module
from image_inspector.storage.backup import set_name
from image_inspector.storage.db import DB_FILENAME, Database
from image_inspector.storage.ledger import LEDGER_FILENAME
from image_inspector.storage.secure import LedgerFailClosedError, SecureStorage
from image_inspector.storage.vault import QuotaExceededError
from tests.kh_harness import DAY, TEST_KMS_CREDENTIAL, Harness, harness, open_storage
from tests.support import images

UK_A = "a" * 64
UK_B = "b" * 64
MARK_ORIGINAL = b"PLAINTEXT-MARKER-ORIGINAL-5d1e"
MARK_PREPARED = b"PLAINTEXT-MARKER-PREPARED-77c0"
MARK_THUMB = b"PLAINTEXT-MARKER-THUMB-0a9b"
MARK_TEXT = "PLAINTEXT-MARKER-RAWTEXT-c4f2"
ALL_MARKS = (MARK_ORIGINAL, MARK_PREPARED, MARK_THUMB, MARK_TEXT.encode())


class Crash(Exception):  # noqa: N818 - an injected crash
    pass


@pytest.fixture
def h(tmp_path: Path) -> Iterator[Harness]:
    with harness(tmp_path / "h") as hh:
        hh.start_kh()
        yield hh


@contextlib.contextmanager
def opened(h: Harness, **kwargs: Any) -> Iterator[tuple[Database, SecureStorage]]:
    db, st = open_storage(h, **kwargs)
    try:
        yield db, st  # type: ignore[misc]
    finally:
        db.close()  # type: ignore[attr-defined]


def store(st: SecureStorage, uk: str = UK_A, original: bytes = MARK_ORIGINAL) -> tuple[str, str]:
    return st.vault.store_image(
        uk, source="photo", fmt="JPEG", width=10, height=10,
        original=original, prepared=MARK_PREPARED, thumb=MARK_THUMB,
    )  # fmt: skip


def files_under(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file() and not p.is_symlink()]


def scan(root: Path, needles: tuple[bytes, ...]) -> list[str]:
    hits = []
    for path in files_under(root):
        data = path.read_bytes()
        hits += [f"{path.relative_to(root)}:{n!r}" for n in needles if n in data]
    return hits


def blob_count(h: Harness) -> int:
    return sum(1 for p in files_under(h.data_dir / "blobs") if not p.name.endswith(".tmp"))


def count(db: Database, sql: str, *args: object) -> int:
    return int(db.connection.execute(sql, args).fetchone()[0])


# ---------------------------------------------------------------------- encryption at rest


def test_round_trip_and_no_plaintext_anywhere(h: Harness) -> None:
    with opened(h) as (_db, st):
        image_id, job = store(st)
        st.vault.record_extraction(UK_A, job, MARK_TEXT)
        assert st.vault.read_blob(UK_A, image_id, "original") == MARK_ORIGINAL
        assert st.vault.read_blob(UK_A, image_id, "prepared") == MARK_PREPARED
        assert st.vault.read_blob(UK_A, image_id, "thumb") == MARK_THUMB
        assert st.vault.read_extraction(UK_A, job) == MARK_TEXT
        st.backups.take()
    # Database, WAL, blobs, ledger copies, backup sets, off-site copies, KMS state, logs.
    assert scan(h.root, ALL_MARKS) == []
    assert MARK_TEXT not in h.logs()
    assert UK_A not in h.logs()


def test_original_with_exif_and_gps_is_kept_byte_exact(h: Harness) -> None:
    original = images.make_jpeg_with_exif((80, 40), 6)
    with opened(h) as (_, st):
        image_id, _ = store(st, original=original)
        assert st.vault.read_blob(UK_A, image_id, "original") == original


@pytest.mark.parametrize(
    "text",
    [
        "  leading and trailing  \n\n",
        "\u202bمبلغ\u202c ۱۲۳٬۴۵۶ ریال\u200f",
        "zero\u200bwidth\u200cjoiner\u200d\ufeff",
        "<b>html</b> &amp; <script>x</script>",
        "123 ۱۲۳ ١٢٣ ¹²³",
        "\r\nCRLF\tTAB\x0b",
        "",
    ],
)
def test_raw_text_is_stored_exactly(h: Harness, text: str) -> None:
    with opened(h) as (_, st):
        _, job = store(st)
        st.vault.record_extraction(UK_A, job, text)
        assert st.vault.read_extraction(UK_A, job) == text


def test_raw_text_is_immutable(h: Harness) -> None:
    with opened(h) as (db, st):
        _, job = store(st)
        st.vault.record_extraction(UK_A, job, "first")
        with pytest.raises(sqlite3.IntegrityError):
            st.vault.record_extraction(UK_A, job, "second")
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.connection.execute("UPDATE extraction_texts SET raw_text = x'00'")
        assert st.vault.read_extraction(UK_A, job) == "first"


def test_tampered_or_swapped_ciphertext_is_refused(h: Harness) -> None:
    with opened(h) as (db, st):
        a, _ = store(st)
        b, _ = store(st, original=b"other original")
        row_a = db.connection.execute(
            "SELECT blob_original FROM images WHERE id = ?", (a,)
        ).fetchone()
        path = next(p for p in files_under(h.data_dir / "blobs") if p.name == row_a[0])
        data = bytearray(path.read_bytes())
        data[-1] ^= 1
        path.write_bytes(bytes(data))
        with pytest.raises(StorageError, match="damaged"):
            st.vault.read_blob(UK_A, a, "original")
        # A valid ciphertext moved under another image's row fails its AAD check.
        db.connection.execute(
            "UPDATE images SET blob_prepared = (SELECT blob_prepared FROM images WHERE id = ?)"
            " WHERE id = ?",
            (a, b),
        )
        with pytest.raises(StorageError, match="damaged"):
            st.vault.read_blob(UK_A, b, "prepared")


def test_key_material_columns_are_wrapped(h: Harness) -> None:
    with opened(h) as (db, st):
        store(st)
        current = st.keys.current_epoch()
        rows = db.connection.execute(
            "SELECT scope, generation, epoch, length(wrapped_key) FROM key_store"
        ).fetchall()
        assert {r[0] for r in rows} == {"user", "image"}
        assert all(r[1] == r[2] == current for r in rows)
        assert all(r[3] > 32 for r in rows)  # sealed: nonce + key + tag, never a raw key


# ---------------------------------------------------------------------- isolation


def test_users_are_isolated(h: Harness) -> None:
    with opened(h) as (db, st):
        a, job_a = store(st, UK_A)
        st.vault.record_extraction(UK_A, job_a, "secret of a")
        store(st, UK_B, original=b"b's image")
        for call in (
            lambda: st.vault.read_blob(UK_B, a, "original"),
            lambda: st.vault.read_extraction(UK_B, job_a),
            lambda: st.vault.purge(UK_B, [a]),
        ):
            with pytest.raises(StorageError, match="not found"):
                call()
        assert st.vault.soft_delete(UK_B, [a]) == 0
        assert [i.id for i in st.vault.list_images(UK_B, deleted=False)] != [a]
        assert st.vault.count_images(UK_A) == (1, 0)
        # Rows can never point at another user's image (composite foreign keys).
        with pytest.raises(sqlite3.IntegrityError):
            db.connection.execute(
                "INSERT INTO processing_jobs (id, user_key, image_id, stage, queued_at,"
                " started_at, status) VALUES (?, ?, ?, 'processing', 0, 0, 'pending')",
                ("f" * 32, UK_B, a),
            )
        # B's image key cannot be opened with A's generation key (AAD binds the account).
        _, g_a = st.keys.user_key(UK_A)[1:]
        assert g_a != st.keys.user_key(UK_B)[2]


def test_isolation_property_random_operations(h: Harness) -> None:
    import random

    rng = random.Random(7)  # noqa: S311 - test data
    users = [c * 64 for c in "cdef"]
    owned: dict[str, list[str]] = {u: [] for u in users}
    with opened(h) as (_, st):
        for step in range(40):
            u = rng.choice(users)
            op = rng.choice(["store", "store", "delete", "restore", "purge", "peek"])
            mine = owned[u]
            other = [i for v, ids in owned.items() if v != u for i in ids]
            if op == "store":
                mine.append(store(st, u, original=f"{u[0]}-{step}".encode())[0])
            elif op == "delete" and mine:
                st.vault.soft_delete(u, [rng.choice(mine)])
            elif op == "restore" and mine:
                st.vault.restore(u, [rng.choice(mine)])
            elif op == "purge" and mine:
                target = rng.choice(mine)
                st.vault.purge(u, [target])
                mine.remove(target)
            elif op == "peek" and other:
                with pytest.raises(StorageError):
                    st.vault.read_blob(u, rng.choice(other), "original")
            for v in users:
                listed = {i.id for d in (False, True) for i in st.vault.list_images(v, deleted=d)}
                assert listed == set(owned[v])
                for image_id in owned[v]:
                    assert st.vault.read_blob(v, image_id, "original").startswith(v[0].encode())


# ---------------------------------------------------------------------- Recently Deleted


def test_soft_delete_restore_and_auto_purge_after_30_days(h: Harness) -> None:
    with opened(h) as (db, st):
        a, _ = store(st)
        assert st.vault.soft_delete(UK_A, [a]) == 1
        assert st.vault.count_images(UK_A) == (0, 1)
        info = st.vault.list_images(UK_A, deleted=True)[0]
        assert info.deleted_at is not None
        assert info.purge_after == pytest.approx(info.deleted_at + epochs.TRASH_RETENTION)
        assert st.vault.restore(UK_A, [a]) == 1
        assert st.vault.count_images(UK_A) == (1, 0)
        st.vault.soft_delete(UK_A, [a])
        h.clock.advance(epochs.TRASH_RETENTION - 60)
        assert st.vault.auto_purge() == 0
        h.clock.advance(120)
        assert st.vault.auto_purge() == 1
        assert count(db, "SELECT COUNT(*) FROM images") == 0
        assert st.ledger is not None
        assert st.ledger.contains("image", a)


# ---------------------------------------------------------------------- purge (§8.3) and G1


def _g1(db: Database, h: Harness, image_id: str) -> None:
    """G1: no key, no row and no blob of the purged image remains."""
    assert count(db, "SELECT COUNT(*) FROM key_store WHERE owner_id = ?", image_id) == 0
    assert count(db, "SELECT COUNT(*) FROM images WHERE id = ?", image_id) == 0
    assert count(db, "SELECT COUNT(*) FROM processing_jobs WHERE image_id = ?", image_id) == 0
    assert blob_count(h) == 0


@pytest.mark.parametrize("case", ["single", "empty_trash", "expiry", "delete_all"])
def test_purge_cases_satisfy_g1_and_leave_no_wrapped_key(h: Harness, case: str) -> None:
    with opened(h) as (db, st):
        a, job = store(st)
        st.vault.record_extraction(UK_A, job, MARK_TEXT)
        wrapped = bytes(
            db.connection.execute(
                "SELECT wrapped_key FROM key_store WHERE owner_id = ?", (a,)
            ).fetchone()[0]
        )
        if case == "single":
            st.vault.purge(UK_A, [a])
        elif case == "empty_trash":
            st.vault.soft_delete(UK_A, [a])
            assert st.vault.empty_trash(UK_A) == 1
        elif case == "expiry":
            st.vault.soft_delete(UK_A, [a])
            h.clock.advance(epochs.TRASH_RETENTION + 1)
            assert st.vault.auto_purge() == 1
        else:
            assert st.vault.delete_all(UK_A) == 1
            assert count(db, "SELECT COUNT(*) FROM users") == 0
            assert count(db, "SELECT COUNT(*) FROM key_store") == 0
        _g1(db, h, a)
        assert count(db, "SELECT COUNT(*) FROM extraction_texts") == 0
    # secure_delete + truncating checkpoint: the wrapped key is in neither file.
    for name in (DB_FILENAME, DB_FILENAME + "-wal"):
        path = h.data_dir / name
        if path.exists():
            assert wrapped not in path.read_bytes()


@pytest.mark.parametrize("point", ["after_ledger", "before_commit", "after_commit", "after_unlink"])
@pytest.mark.parametrize("operation", ["purge", "delete_all"])
def test_crash_at_each_purge_step_is_completed_at_start(
    h: Harness, point: str, operation: str
) -> None:
    with opened(h) as (_, st):
        a, _ = store(st)

        def crash(at: str) -> None:
            if at == point:
                raise Crash(at)

        st.vault.fault = crash

        def run() -> None:
            if operation == "purge":
                st.vault.purge(UK_A, [a])
            else:
                st.vault.delete_all(UK_A)

        with pytest.raises(Crash):
            run()
    with opened(h) as (db, st):
        _g1(db, h, a)
        if operation == "delete_all":
            assert count(db, "SELECT COUNT(*) FROM users") == 0
        assert st.keys.invariant_problems() == []


def test_purge_refused_without_durable_ledger(h: Harness) -> None:
    with opened(h) as (db, st):
        a, _ = store(st)
        backup_copy = h.root / "backup" / "ledger" / LEDGER_FILENAME
        backup_copy.unlink()
        backup_copy.mkdir()  # an append to this path fails
        with pytest.raises(StorageError, match="ledger"):
            st.vault.purge(UK_A, [a])
        assert count(db, "SELECT COUNT(*) FROM images") == 1  # nothing deleted half-way


def test_orphan_blobs_are_swept(h: Harness) -> None:
    with opened(h) as (_, st):
        store(st)
        st.blobs.put("e" * 32, b"orphan")
        assert blob_count(h) == 4
        assert st.vault.sweep_orphans() == 1
        assert blob_count(h) == 3


# ---------------------------------------------------------------------- ledger (§8.2)


def _ledger_copies(h: Harness) -> list[Path]:
    return [h.data_dir / "ledger" / LEDGER_FILENAME, h.root / "backup" / "ledger" / LEDGER_FILENAME]


def _with_purge(h: Harness) -> str:
    with opened(h) as (_, st):
        a, _ = store(st)
        store(st, original=b"kept")
        st.vault.purge(UK_A, [a])
    return a


def test_one_broken_ledger_copy_is_repaired(h: Harness) -> None:
    _with_purge(h)
    data_copy, backup_copy = _ledger_copies(h)
    good = backup_copy.read_bytes()
    data_copy.write_bytes(good.replace(b'"image"', b'"user"'))
    with opened(h) as (_, st):
        assert st.ledger is not None
        assert st.ledger.chain.head[0] == 1
    assert data_copy.read_bytes() == good


@pytest.mark.parametrize("damage", ["missing", "broken", "truncated", "forged"])
def test_ledger_fails_closed(h: Harness, damage: str) -> None:
    _with_purge(h)
    for copy in _ledger_copies(h):
        data = copy.read_bytes()
        if damage == "missing":
            copy.unlink()
        elif damage == "broken":
            copy.write_bytes(b"not a ledger\n")
        elif damage == "truncated":
            copy.write_bytes(b"")
        else:
            entry = json.loads(data.splitlines()[0])
            entry["target"] = "0" * 32
            copy.write_bytes(json.dumps(entry).encode() + b"\n")
    db, st = open_storage(h, start=False)
    try:
        with pytest.raises(LedgerFailClosedError):
            st.start()  # type: ignore[attr-defined]
    finally:
        db.close()  # type: ignore[attr-defined]


def test_ledger_prune_keeps_chain_verifiable(h: Harness) -> None:
    _with_purge(h)
    with opened(h) as (_, st):
        assert st.ledger is not None
        assert st.ledger.prune(h.clock.now() + 1) == 1
        assert st.ledger.chain.tombstones() == set()
    with opened(h) as (_, st):  # the checkpoint still reaches the recorded head
        assert st.started


# ---------------------------------------------------------------------- quota (§7.5)


def test_quota_is_enforced_before_anything_is_kept(h: Harness) -> None:
    with opened(h, quota_bytes=1024) as (db, st):
        with pytest.raises(QuotaExceededError):
            st.vault.check_quota(UK_A, 2048)
        with pytest.raises(QuotaExceededError):
            store(st, original=b"x" * 2000)
        assert count(db, "SELECT COUNT(*) FROM images") == 0
        assert blob_count(h) == 0
        a, _ = store(st, original=b"small")
        st.vault.soft_delete(UK_A, [a])
        assert st.vault.quota_used(UK_A) > 0  # Recently Deleted still counts


# ---------------------------------------------------------------------- migrations


def _v1_database(path: Path) -> None:
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    for statement in migrate_module.split_statements(migrate_module.migrations()[0].sql):
        conn.execute(statement)
    conn.execute("PRAGMA user_version = 1")
    conn.execute(
        "INSERT INTO user_settings (user_key, settings_json, created_day, last_seen_day)"
        " VALUES (?, '{}', '2026-01-01', '2026-01-01')",
        (UK_A,),
    )
    conn.close()


def test_migration_from_v1_backup_and_rerun(tmp_path: Path) -> None:
    path = tmp_path / "data" / DB_FILENAME
    path.parent.mkdir(mode=0o700)
    _v1_database(path)
    db = Database(path, backup_dir=tmp_path / "pre")
    db.open()
    assert db.migration is not None
    assert (db.migration.from_version, db.migration.to_version) == (
        1,
        migrate_module.target_version(),
    )
    backup = db.migration.backup
    assert backup is not None
    assert backup.stat().st_mode & 0o077 == 0
    assert count(db, "SELECT COUNT(*) FROM user_settings") == 1  # data preserved
    db.close()
    rollback = sqlite3.connect(backup)
    assert rollback.execute("PRAGMA user_version").fetchone()[0] == 1
    assert rollback.execute("SELECT COUNT(*) FROM user_settings").fetchone()[0] == 1
    assert rollback.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    rollback.close()
    db = Database(path, backup_dir=tmp_path / "pre")
    db.open()  # re-run: no-op, no second backup
    assert db.migration is not None
    assert db.migration.backup is None
    assert db.migration.from_version == db.migration.to_version == migrate_module.target_version()
    db.close()
    assert len(list((tmp_path / "pre").iterdir())) == 1


def test_pre_migration_copies_expire_after_six_days(tmp_path: Path) -> None:
    path = tmp_path / "data" / DB_FILENAME
    path.parent.mkdir(mode=0o700)
    _v1_database(path)
    db = Database(path, backup_dir=tmp_path / "pre")
    db.open()
    assert db.migration is not None
    backup = db.migration.backup
    assert backup is not None
    db.close()
    taken = int(backup.name.rsplit("-", 1)[1].removesuffix(".sqlite3")) / 1000
    stray = tmp_path / "pre" / "unexpected.bin"
    stray.write_bytes(b"x")
    retention = migrate_module.PRE_MIGRATION_RETENTION_SECONDS
    assert retention == epochs.BACKUP_RETENTION
    # Just before 6 days: the copy stays; an unknown file is removed at once.
    assert migrate_module.expire_pre_migration(tmp_path / "pre", taken + retention - 1) == 1
    assert backup.exists()
    assert not stray.exists()
    assert migrate_module.expire_pre_migration(tmp_path / "pre", taken + retention) == 1
    assert not backup.exists()


def test_failing_migration_rolls_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "data" / DB_FILENAME
    path.parent.mkdir(mode=0o700)
    _v1_database(path)
    real = migrate_module.migrations()
    broken = [real[0], migrate_module.Migration(2, "0002_broken.sql", real[1].sql + "\nNOT SQL;")]
    monkeypatch.setattr(migrate_module, "migrations", lambda: broken)
    db = Database(path, backup_dir=tmp_path / "pre")
    with pytest.raises(StorageError, match="migration failed"):
        db.open()
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "images" not in tables
    conn.close()


# ---------------------------------------------------------------------- backups and restore


def _restore(h: Harness, *args: str) -> subprocess.CompletedProcess[str]:
    env = h.env(BACKUP_DIR=str(h.root / "backup"), OFFSITE_DIR=str(h.root / "offsite"))
    return subprocess.run(  # noqa: S603
        [sys.executable, "-m", "image_inspector.storage.restore", *args],
        env=env, capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip


def test_restore_never_resurrects_a_purged_image(h: Harness) -> None:
    with opened(h) as (_, st):
        kept, _ = store(st, original=b"kept image")
        gone, _ = store(st, original=MARK_ORIGINAL)
        set_id = st.backups.take()
        assert set_id is not None
        st.vault.purge(UK_A, [gone])
    out = _restore(h, "--set", str(h.root / "backup" / "sets" / set_name(set_id)))
    assert out.returncode == 0, out.stderr
    assert "1 images" in out.stdout
    with opened(h) as (db, st):
        assert st.vault.read_blob(UK_A, kept, "original") == b"kept image"
        assert count(db, "SELECT COUNT(*) FROM images WHERE id = ?", gone) == 0
        assert count(db, "SELECT COUNT(*) FROM key_store WHERE owner_id = ?", gone) == 0
        assert st.keys.invariant_problems() == []
    assert scan(h.data_dir, (MARK_ORIGINAL,)) == []


def test_restore_refused_while_bot_runs_and_without_live_ledger(h: Harness) -> None:
    with opened(h) as (_, st):
        store(st)
        set_id = st.backups.take()
        assert set_id is not None
        from image_inspector.storage.restore import bot_lock

        with bot_lock(h.data_dir):
            out = _restore(h, "--set", str(h.root / "backup" / "sets" / set_name(set_id)))
        assert out.returncode == 3
    for copy in _ledger_copies(h):
        copy.unlink()
    out = _restore(h, "--set", str(h.root / "backup" / "sets" / set_name(set_id)))
    assert out.returncode == 3
    assert "ledger" in out.stderr


def test_backup_expiry_in_both_locations_and_restore_refusal(h: Harness) -> None:
    with opened(h) as (_, st):
        store(st)
        set_id = st.backups.take()
        assert set_id is not None
        name = set_name(set_id)
        local = h.root / "backup" / "sets" / name
        epoch = st.keys.current_epoch()
        assert epoch is not None
        expiry = epochs.start_of(epoch, 0.0) + epochs.BACKUP_RETENTION
        assert st.offsite is not None
        assert st.offsite.list() == {name: expiry}
        h.clock.set(expiry - 1)
        assert st.backups.verify().expired_local == 0
        assert local.exists()
        h.clock.set(expiry)
        assert st.backups.verify().expired_local == 1
        assert not local.exists()
        assert st.offsite.list() == {}
        assert not (h.root / "offsite" / name).exists()


def test_stray_backup_is_reported_and_expired(h: Harness) -> None:
    with opened(h) as (_, st):
        store(st)
        set_id = st.backups.take()
        assert set_id is not None
        local = h.root / "backup" / "sets" / set_name(set_id)
        stray = local.with_name("f" * 32 + ".iibk")
        stray.write_bytes(local.read_bytes())
        assert st.backups.verify().stray == 1
        epoch = st.keys.current_epoch()
        assert epoch is not None
        h.clock.set(epochs.start_of(epoch, 0.0) + epochs.BACKUP_RETENTION)
        st.backups.verify()
        assert not stray.exists()


def test_one_set_per_epoch(h: Harness) -> None:
    with opened(h) as (_, st):
        assert st.backups.take() is not None
        assert st.backups.take() is None


def test_restore_from_offsite_copy_only(h: Harness) -> None:
    with opened(h) as (_, st):
        a, _ = store(st, original=b"offsite only")
        set_id = st.backups.take()
        assert set_id is not None
    (h.root / "backup" / "sets" / set_name(set_id)).unlink()
    out = _restore(h, "--offsite", set_name(set_id))
    assert out.returncode == 0, out.stderr
    with opened(h) as (_, st):
        assert st.vault.read_blob(UK_A, a, "original") == b"offsite only"


def test_schedule_versions_destroyed_with_emulator_delay(tmp_path: Path) -> None:
    """Destruction starts at S_e + 6 days and, with the emulator's 24 h delay, is complete by
    S_e + 7 days; the verifier confirms it and never asks for anything earlier."""
    with harness(tmp_path / "h", destroy_delay=DAY) as hh:
        hh.start_kh()
        with opened(hh) as (_, st):
            e = st.keys.current_epoch()
            assert e is not None
            st.backups.note_versions()
            ref = st.backups.inventory()["versions"][str(e)]
            kms = EmulatorKeyManager(str(hh.kms_socket), TEST_KMS_CREDENTIAL)
            vref = VersionRef.decode(ref)
            assert kms.status(vref).state == "enabled"
            hh.clock.set(epochs.destroy_at(e, 0.0) - 1)
            assert hh.client().call("kms_request_destroy", refs=[ref])["sent"] == 0
            assert kms.status(vref).state == "enabled"
            hh.clock.set(epochs.destroy_at(e, 0.0) + 1)
            assert kms.status(vref).state == "destroy_pending"
            hh.clock.set(epochs.destroyed_by(e, 0.0))
            assert kms.status(vref).state == "destroyed"
            with pytest.raises(KmsRefusedError):
                kms.unwrap(vref, b"\0" * 60, b"")


def test_offsite_unreachable_keeps_local_set_and_alerts(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []
    monkeypatch.setattr("image_inspector.storage.backup.alert", sent.append)
    with opened(h) as (_, st):
        store(st)
        (h.root / "offsite").rmdir()
        set_id = st.backups.take()
        assert set_id is not None
        assert st.backups.inventory()["sets"][set_id]["locations"] == ["local"]
        assert "offsite_unreachable" in sent
        assert st.backups.verify().offsite_ok is False
