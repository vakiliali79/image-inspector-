"""Failure and recovery cases of P7 not covered by AC-K1 to AC-K11 (Plan §8.9 F1-F10,
DELIVERY_PLAN P7 "Failure and recovery tests"), with real processes and the file clock."""

import io
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from PIL import Image

from image_inspector import epochs
from image_inspector.pipeline.vision_prep import make_thumbnail
from image_inspector.storage.db import DB_FILENAME
from image_inspector.storage.ledger import LEDGER_FILENAME
from tests.kh_harness import Harness, harness
from tests.support import images
from tests.test_key_management import UK, bot, kh_status, kms, kms_versions, start


@pytest.fixture
def h(tmp_path: Path) -> Iterator[Harness]:
    with harness(tmp_path / "h") as hh:
        hh.start_kh()
        yield hh


def _blob_files(h: Harness) -> list[Path]:
    return [p for p in (h.data_dir / "blobs").rglob("*") if p.is_file()]


def test_bot_killed_while_persisting(h: Harness) -> None:
    with bot(h) as b:
        b.ok("start")
        kept, _ = b.ok("store", user=UK, data="kept")
        reply = b("store_killed", user=UK, data="half written")
        assert reply == {"ok": False, "error": "exited", "code": 9}
    assert len(_blob_files(h)) == 3 + 2  # one finished orphan blob and one partial write
    with bot(h) as b:
        b.ok("start")  # start-up sweep: interrupted writes and unreferenced blobs go
        assert b.ok("read_all") == {kept: "kept"}
        assert b.ok("state")["images"] == 1
    assert len(_blob_files(h)) == 3


def test_start_with_wrong_key_is_maintenance(h: Harness) -> None:
    with bot(h) as b:
        b.ok("start")
        b.ok("store", user=UK, data="x")
    h.stop_kh()
    conn = sqlite3.connect(h.data_dir / DB_FILENAME)
    conn.execute("UPDATE epoch_keys SET key_check = ? WHERE state = 'current'", ("0" * 32,))
    conn.commit()
    conn.close()
    h.start_kh()
    assert kh_status(h)["available"] is False  # the key-check value does not match
    with bot(h) as b:
        reply = b("start")
        assert reply["ok"] is False
        assert reply["error"] == "KeysUnavailableError"


def test_start_with_missing_key_rows_fails_closed(h: Harness) -> None:
    with bot(h) as b:
        b.ok("start")
        b.ok("store", user=UK, data="x")
    conn = sqlite3.connect(h.data_dir / DB_FILENAME)
    conn.execute("DELETE FROM epoch_keys")
    conn.commit()
    conn.close()
    with bot(h) as b:
        reply = b("start")
        assert reply["ok"] is False
        assert reply["error"] == "LedgerFailClosedError"  # content without keys: refused


def test_one_ledger_copy_removed_is_restored_with_alert(h: Harness) -> None:
    with bot(h) as b:
        b.ok("start")
        image, _ = b.ok("store", user=UK, data="x")
        b.ok("purge", user=UK, image=image)
    copy = h.root / "backup" / "ledger" / LEDGER_FILENAME
    good = copy.read_bytes()
    copy.unlink()
    with bot(h) as b:
        b.ok("start")
        assert "ledger_copy_missing" in {k for k, _ in b.alerts}
    assert copy.read_bytes() == good


def test_kms_that_fails_to_destroy_is_alerted_and_asked_again(tmp_path: Path) -> None:
    with harness(tmp_path / "h", fail_destroy=True) as h:
        h.start_kh()
        with bot(h) as b:
            b.ok("start")
            c = b.ok("state")["current"]
        for d in range(1, 8):  # rolls keep the key holder's keys young
            h.clock.set(start(c + d) + 60)
            with bot(h) as b:
                b.ok("start")
                b.ok("tick")
        with bot(h) as b:
            h.clock.set(epochs.destroyed_by(c, 0.0) + 2 * 3600)
            b.ok("start")
            b.ok("tick")
            assert "kms_destroy_pending" in {k for k, _ in b.alerts}
        state = [v for v in kms_versions(h) if v["destroy_at"] == epochs.destroy_at(c, 0.0)]
        assert state[0]["state"] != "destroyed"  # the emulator refused to destroy


def test_service_stopped_through_a_destruction_time(h: Harness) -> None:
    with bot(h) as b:
        b.ok("start")
        b.ok("store", user=UK, data="x")
        c = b.ok("state")["current"]
    # Everything stops (bot, key holder, KMS) across S_c + 6 d and S_c + 7 d.
    h.stop_kh()
    h.stop_kms()
    h.clock.set(epochs.destroyed_by(c, 0.0) + 60)
    h.start_kms()
    kms(h).info()  # any request: the emulator applies its provider-side lifecycle first
    versions = {v["destroy_at"]: v["state"] for v in kms_versions(h)}
    assert versions[epochs.destroy_at(c, 0.0)] == "destroyed"  # deadline met while stopped
    h.start_kh()
    status = kh_status(h)
    assert c not in status["held"]
    assert status["available"] is False
    with bot(h) as b:
        assert b("start")["error"] == "KeysUnavailableError"


def test_thumbnail_and_prepared_image_carry_no_metadata() -> None:
    with Image.open(io.BytesIO(images.make_jpeg_with_exif((400, 200), 6))) as original:
        assert original.getexif()
        thumb = make_thumbnail(original)
    with Image.open(io.BytesIO(thumb)) as out:
        assert not out.getexif()
        assert "exif" not in out.info
        assert max(out.size) <= 320
