"""Disaster-recovery drill (P14): simulated loss of the server's disks.

Simulated with the KMS emulator and a local directory standing in for the off-site target
(no real KMS or off-site service exists in this project yet; the production drill is P15
and an owner action). The data directory and the local backup volume are destroyed; only
the off-site copy and the KMS survive. A fresh key holder restores from the off-site set,
and a fresh bot reads the data, with a deletion made after the set still applied. With the
backup volume lost as well, the restore refuses (finding F-1).
"""

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from image_inspector.storage.db import DB_FILENAME
from tests.kh_harness import Harness, harness
from tests.test_key_management import UK, _restore, bot, db_rows


@pytest.fixture
def h(tmp_path: Path) -> Iterator[Harness]:
    with harness(tmp_path / "h") as hh:
        (hh.root / "offsite").mkdir(mode=0o700, exist_ok=True)
        hh.start_kh()
        yield hh


def _store_backup_then_purge(h: Harness) -> tuple[str, str, str]:
    """Two images and a set; then one image is purged after the set was taken."""
    with bot(h) as b:
        b.ok("start")
        kept, _ = b.ok("store", user=UK, data="KEPT-THROUGH-LOSS")
        gone, _ = b.ok("store", user=UK, data="PURGED-AFTER-SET")
        b.ok("backup")
        b.ok("purge", user=UK, image=gone)
    names = [p.name for p in (h.root / "offsite").glob("*.iibk")]
    assert len(names) == 1
    return kept, gone, names[0]


def test_data_disk_loss_restore_from_offsite(h: Harness) -> None:
    """The data disk is lost; the backup volume (with its ledger copy) survives."""
    kept, gone, name = _store_backup_then_purge(h)
    h.stop_kh()  # the key holder's memory is lost with the machine
    shutil.rmtree(h.data_dir)
    shutil.rmtree(h.root / "backup" / "sets")  # local sets lost too; off-site copy only
    h.data_dir.mkdir(mode=0o700)
    out = _restore(h, "--offsite", name)
    assert out.returncode == 0, out.stderr
    h.start_kh()
    with bot(h) as b:
        b.ok("start")
        assert b.ok("read", user=UK, image=kept) == "KEPT-THROUGH-LOSS"
        assert b.ok("state")["problems"] == []
    # The purge made after the set is applied from the surviving ledger copy.
    assert db_rows(h, "SELECT COUNT(*) FROM images WHERE id = ?", gone) == [(0,)]
    for file in (DB_FILENAME, DB_FILENAME + "-wal"):
        path = h.data_dir / file
        assert not path.exists() or b"PURGED-AFTER-SET" not in path.read_bytes()


def test_total_server_loss_is_refused_fail_closed(h: Harness) -> None:
    """Finding F-1 (PHASE_14.md): with the data disk and the backup volume both lost, no
    live ledger copy exists, and the restore refuses rather than risk bringing back
    deletions made after the newest set. Recorded as an owner decision, not changed."""
    _, _, name = _store_backup_then_purge(h)
    h.stop_kh()
    shutil.rmtree(h.data_dir)
    shutil.rmtree(h.root / "backup")
    h.data_dir.mkdir(mode=0o700)
    out = _restore(h, "--offsite", name)
    assert out.returncode == 3
    assert "no valid ledger copy" in out.stderr
    assert not (h.data_dir / DB_FILENAME).exists()
