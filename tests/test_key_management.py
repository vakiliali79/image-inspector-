"""AC-K1 to AC-K11 (Plan §8.7, §8.9): real processes, the KMS emulator and one simulated
file clock.

* the KMS emulator and the key holder run as separate processes (``tests/kh_harness.py``);
* the bot side runs as its own process (``tests/kh_bot.py``), without the KMS credential;
  a new process is a bot restart with a fresh registration at the key holder;
* time is the shared file clock; every deadline is checked against ``image_inspector.epochs``.
"""

import base64
import contextlib
import ctypes
import itertools
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from image_inspector import epochs
from image_inspector.crypto import aead
from image_inspector.ipc import b64
from image_inspector.keyholder.client import KeyHolderClient, KeyHolderRefusedError
from image_inspector.kms.base import KmsRefusedError, KmsUnavailableError, VersionRef
from image_inspector.kms.emulator import STATE_NAME, EmulatorKeyManager
from image_inspector.storage.backup import extract_set, read_header
from image_inspector.storage.db import DB_FILENAME
from image_inspector.storage.keys import LEDGER_MAC_AAD, image_aad, kh_full_aad, set_aad, user_aad
from image_inspector.storage.secure import AlertSchedule
from tests.kh_harness import DAY, TEST_KMS_CREDENTIAL, Harness, harness, wait_until

REPO = Path(__file__).resolve().parent.parent
UK = "a" * 64
HOUR = 3600.0


def start(e: int) -> float:  # S_e
    return epochs.start_of(e, 0.0)


# ---------------------------------------------------------------------- helpers


class Bot:
    """One life of the bot-side storage client (a separate process, no KMS credential)."""

    def __init__(self, h: Harness) -> None:
        env = h.env()
        env.pop("KMS_CREDENTIAL")
        env.pop("KMS_EMULATOR_SOCKET")
        self.log = h.root / f"bot.{time.monotonic_ns()}.log"
        h.log_files.append(self.log)
        with self.log.open("wb") as err:
            self.proc = subprocess.Popen(  # noqa: S603
                [sys.executable, "-m", "tests.kh_bot", str(h.root)],
                env=env, cwd=REPO, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
                text=True,
            )  # fmt: skip
        self.alerts: list[tuple[str, float]] = []

    @property
    def pid(self) -> int:
        return self.proc.pid

    def __call__(self, op: str, **kw: Any) -> dict[str, Any]:
        assert self.proc.stdin is not None
        assert self.proc.stdout is not None
        try:
            self.proc.stdin.write(json.dumps({"op": op, **kw}) + "\n")
            self.proc.stdin.flush()
        except BrokenPipeError:
            return {"ok": False, "error": "exited", "code": self.proc.wait(10)}
        line = self.proc.stdout.readline()
        if not line:
            return {"ok": False, "error": "exited", "code": self.proc.wait(10)}
        reply: dict[str, Any] = json.loads(line)
        self.alerts += [(str(a[0]), float(a[1])) for a in reply["alerts"]]
        return reply

    def ok(self, op: str, **kw: Any) -> Any:
        reply = self(op, **kw)
        assert reply["ok"], reply
        return reply["result"]

    def _release(self) -> None:
        for stream in (self.proc.stdin, self.proc.stdout):
            with contextlib.suppress(OSError):
                if stream is not None:
                    stream.close()

    def close(self) -> None:
        if self.proc.poll() is None:
            assert self.proc.stdin is not None
            with contextlib.suppress(OSError):
                self.proc.stdin.close()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(10)
        self._release()

    def kill(self) -> None:
        self.proc.kill()
        self.proc.wait(10)
        self._release()


@pytest.fixture
def h(tmp_path: Path) -> Iterator[Harness]:
    with harness(tmp_path / "h") as hh:
        hh.start_kh()
        yield hh


@contextlib.contextmanager
def bot(h: Harness) -> Iterator[Bot]:
    b = Bot(h)
    try:
        yield b
    finally:
        b.close()


def alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (FileNotFoundError, ProcessLookupError, IndexError):
        return False
    return state not in ("Z", "X")


def kms(h: Harness) -> EmulatorKeyManager:
    return EmulatorKeyManager(str(h.kms_socket), TEST_KMS_CREDENTIAL)


def db_rows(h: Harness, sql: str, *args: object) -> list[tuple[Any, ...]]:
    conn = sqlite3.connect(f"file:{h.data_dir / DB_FILENAME}?mode=ro", uri=True)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def epoch_key(h: Harness, e: int) -> bytes:
    """The test's own copy of E_e, through the emulator (for scans of files and memory)."""
    ((ref, wrapped),) = db_rows(h, "SELECT key_ref, wrapped_key FROM epoch_keys WHERE epoch = ?", e)
    return kms(h).unwrap(
        VersionRef.decode(ref), bytes(wrapped), aead.aad("epoch-key", "test", e, ref)
    )


def needles(key: bytes) -> tuple[bytes, ...]:
    return (key, key.hex().encode(), base64.b64encode(key), base64.urlsafe_b64encode(key))


def files_with(root: Path, keys: list[bytes]) -> list[str]:
    hits = []
    for path in root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            data = path.read_bytes()
            hits += [str(path) for k in keys for n in needles(k) if n in data]
    return hits


def memory_of(pid: int) -> bytes:
    """A memory dump of a running process (test hook; needs CAP_SYS_PTRACE, as root has)."""
    chunks = []
    with open(f"/proc/{pid}/maps") as maps, open(f"/proc/{pid}/mem", "rb", 0) as mem:
        for line in maps:
            span, perms = line.split()[:2]
            if "r" not in perms or "[vvar" in line or "[vsyscall" in line:
                continue
            start, end = (int(x, 16) for x in span.split("-"))
            with contextlib.suppress(OSError, ValueError, OverflowError):
                mem.seek(start)
                chunks.append(mem.read(end - start))
    return b"".join(chunks)


def kms_versions(h: Harness) -> list[dict[str, Any]]:
    state = json.loads((h.kms_state / STATE_NAME).read_text())
    return [v for k in state["keys"].values() for v in k["versions"].values()]


def kinds(alerts: list[tuple[str, float]]) -> set[str]:
    return {k for k, _ in alerts}


def kh_status(h: Harness) -> dict[str, Any]:
    client = h.client()
    client.hello()
    return client.status()


def roll_day(h: Harness, day_epoch: int) -> dict[str, Any]:
    """A bot life at the start of epoch ``day_epoch``: start, tick (roll, backup, hand-over)."""
    h.clock.set(start(day_epoch) + 60)
    with bot(h) as b:
        b.ok("start")
        return b.ok("tick")  # type: ignore[no-any-return]


# ---------------------------------------------------------------------- AC-K1


def test_ac_k1_kms_outage_twelve_days(h: Harness) -> None:
    with bot(h) as b:
        b.ok("start")
        image, _ = b.ok("store", user=UK, data="before the outage")
        state = b.ok("state")
    c = state["current"]
    assert state["pool"] == epochs.POOL_SIZE  # top-up succeeded right before the outage
    h.stop_kms()  # unreachable from now on: any KMS call fails
    alerts: list[tuple[str, float]] = []
    for d in range(1, 6):
        old_pid = kh_status(h)["pid"]
        h.clock.set(start(c + d) + 60)
        with bot(h) as b:
            b.ok("start")  # bot restart during the outage: through the key holder only
            tick = b.ok("tick")
            assert tick["roll"] == "committed", tick
            assert tick["backup"], tick
            assert tick["handed_over"], tick
            assert b.ok("read", user=UK, image=image) == "before the outage"
            st = b.ok("state")
            assert st["current"] == c + d
            assert st["generations"] == [c + d]
            assert st["pool"] == epochs.POOL_SIZE - d
            alerts += b.alerts
        wait_until(lambda: not alive(old_pid), "old key holder to exit")  # noqa: B023
        assert kh_status(h)["held"] == list(range(c + d, c + 6))
    assert ("topup_failed", start(c + 1) + 60) in alerts  # the first failed top-up
    assert set_epochs(h) == set(range(c + 1, c + 6))  # rolls 1-5 and their backup sets
    # Pool empty: no roll and no backup from now on; one bot life keeps ticking (every 3
    # hours here: enough to observe the 6-hour alert windows).
    with bot(h) as b:
        h.clock.set(start(c + 6) + 60)
        b.ok("start")
        t = start(c + 6) + 60
        while t < start(c + 11) - HOUR:
            h.clock.set(t)
            tick = b.ok("tick")
            assert tick["roll"] is None
            assert tick["backup"] is None
            t += 3 * HOUR
        assert b.ok("read", user=UK, image=image) == "before the outage"
        alerts += b.alerts
        assert b.ok("state")["current"] == c + 5
    assert set_epochs(h) <= set(range(c + 1, c + 6))  # nothing new; older sets expired
    # Alerts: first failure, then daily, then every 6 hours from day 5 of the outage.
    topups = sorted(t for k, t in alerts if k in ("topup_failed", "roll_escalation"))
    for day in range(1, 5):
        assert any(start(c + day) <= t < start(c + day + 1) for t in topups), day
    window = start(c + 6)
    while window + 6 * HOUR < start(c + 11) - HOUR:
        assert any(window <= t < window + 6 * HOUR for t in topups), window - start(c)
        window += 6 * HOUR
    assert "roll_failed" in kinds(alerts)
    # S_{c+5} + 6 days: the last epoch's key is dropped and refused; nothing extends it.
    h.clock.set(epochs.hard_limit(c + 5, 0.0))
    wait_until(lambda: not h.kh_socket.exists() or not _kh_answers(h), "key holder exit", 20)
    with bot(h) as b:
        reply = b("start")
        assert not reply["ok"]
        assert reply["error"] == "KeysUnavailableError"
    # By S_{c+5} + 7 days every version is destroyed, each at its original time.
    h.clock.set(epochs.destroyed_by(c + 5, 0.0))
    h.start_kms()
    with pytest.raises(KmsRefusedError):
        epoch_key(h, c + 5)
    versions = kms_versions(h)
    assert {v["state"] for v in versions} == {"destroyed"}
    assert sorted(v["destroy_at"] for v in versions) == [
        epochs.destroy_at(e, 0.0) for e in range(c, c + 6)
    ]


def set_epochs(h: Harness) -> set[int]:
    found = set()
    for path in (h.root / "backup" / "sets").glob("*.iibk"):
        with path.open("rb") as handle:
            found.add(read_header(handle).epoch)
    return found


def _kh_answers(h: Harness) -> bool:
    try:
        KeyHolderClient(str(h.kh_socket), timeout=1.0).call("status")
    except Exception:
        return False
    return True


def test_alert_schedule_first_daily_then_six_hourly(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[float] = []
    schedule = AlertSchedule("topup_failed", "roll_escalation")
    now = 0.0
    monkeypatch.setattr("image_inspector.storage.secure.alert", lambda kind: sent.append(now))
    for step in range(0, int(7 * DAY), 900):
        now = 1000.0 + step
        schedule.fail(now, origin=1000.0)
    rel = [t - 1000.0 for t in sent]
    assert rel[:5] == [0.0, DAY, 2 * DAY, 3 * DAY, 4 * DAY]
    assert rel[5] == 5 * DAY
    assert all(b - a == 6 * HOUR for a, b in itertools.pairwise(rel[5:]))


# ---------------------------------------------------------------------- AC-K2


def test_ac_k2_restarts_during_outage(h: Harness) -> None:
    with bot(h) as b:
        b.ok("start")
        image, _ = b.ok("store", user=UK, data="kept")
        c = b.ok("state")["current"]
    e_c, e_n = epoch_key(h, c), epoch_key(h, c + 1)
    h.stop_kms()
    # (a) bot restarted during the outage: resumes through the key holder, no KMS call.
    with bot(h) as b:
        b.ok("start")
        assert b.ok("read", user=UK, image=image) == "kept"
    # (b) planned hand-over during the outage, after a committed roll.
    old = kh_status(h)["pid"]
    tick = roll_day(h, c + 1)
    assert tick["roll"] == "committed"
    assert tick["handed_over"]
    wait_until(lambda: not alive(old), "old key holder to exit")
    status = kh_status(h)
    assert status["pid"] != old
    assert c not in status["held"]
    assert status["current"] == c + 1
    client = h.client()
    client.hello()
    with pytest.raises(KeyHolderRefusedError):  # the retired key is gone from the successor
        client.call("unwrap", purpose="user", epoch=c, aad=b64(b"x"), data=b64(b"\0" * 60))
    sockdir = h.kh_socket.parent.parent
    for root in (h.root, sockdir):
        assert files_with(root, [e_c, e_n]) == []
    assert all(n.decode() not in h.logs() for k in (e_c, e_n) for n in needles(k)[1:])
    # (c) key holder killed during the outage: F4.
    os.kill(status["pid"], signal.SIGKILL)
    wait_until(lambda: not alive(status["pid"]), "key holder to die")
    h.clock.set(start(c + 2) + 60)
    with bot(h) as b:
        reply = b("start")
        assert not reply["ok"]
        assert reply["error"] == "KeysUnavailableError"
        assert not b("store", user=UK, data="new")["ok"]  # no new images
        assert not b("tick")["ok"] or b.ok("tick")["roll"] is None  # no roll, no backup
    assert len(list((h.root / "backup" / "sets").glob("*.iibk"))) == 1
    # Destruction proceeds on schedule while the key holder is down.
    h.start_kms()
    assert {v["destroy_at"] for v in kms_versions(h)} == {
        epochs.destroy_at(e, 0.0) for e in range(c, c + 6)
    }
    # KMS back: the key holder reloads only epochs before their S_e + 6 days and resumes.
    h.start_kh()
    status = kh_status(h)
    assert status["held"] == list(range(c + 1, c + 6))
    with bot(h) as b:
        b.ok("start")
        assert b.ok("tick")["roll"] == "committed"
        assert b.ok("read", user=UK, image=image) == "kept"


# ---------------------------------------------------------------------- AC-K3


def test_ac_k3_server_restart(h: Harness) -> None:
    with bot(h) as b:
        b.ok("start")
        image, _ = b.ok("store", user=UK, data="survives reboots")
    # Simulated reboot during the outage: every process and the tmpfs socket volume go.
    h.stop_kms()
    h.stop_kh()
    shutil.rmtree(h.kh_socket.parent)
    h.start_kh()
    assert kh_status(h)["held"] == []
    with bot(h) as b:
        reply = b("start")
        assert not reply["ok"]
        assert reply["error"] == "KeysUnavailableError"
    # Reboot with the KMS reachable: normal start through KMS unwrap.
    h.stop_kh()
    shutil.rmtree(h.kh_socket.parent)
    h.start_kms()
    h.start_kh()
    assert kh_status(h)["available"] is True
    with bot(h) as b:
        b.ok("start")
        assert b.ok("read", user=UK, image=image) == "survives reboots"


# ---------------------------------------------------------------------- AC-K4


def test_ac_k4_expired_key_material(tmp_path: Path) -> None:
    with harness(tmp_path / "h", destroy_delay=DAY) as h:
        h.start_kh()
        with bot(h) as b:
            b.ok("start")
            image, _ = b.ok("store", user=UK, data="cached")
            c = b.ok("state")["current"]
        # A long-lived bot life that has unwrapped generation c, with its watchdog.
        long_lived = Bot(h)
        long_lived.ok("start")
        assert long_lived.ok("read", user=UK, image=image) == "cached"
        limit = long_lived.ok("watchdog")
        assert limit == epochs.hard_limit(c, 0.0)
        roll_day(h, c + 1)  # another life rolls to c+1; the key holder hands over
        h.clock.set(epochs.hard_limit(c, 0.0) - 60)
        assert long_lived.ok("read", user=UK, image=image) == "cached"  # still in its limit
        # Production check of process age: nothing older than its limit.
        status = kh_status(h)
        assert status["lifetime_limit"] > h.clock.now()
        h.clock.set(epochs.hard_limit(c, 0.0))
        reply = long_lived("read", user=UK, image=image)
        assert not reply["ok"]  # refused by the key holder (client exceeded its lifetime)
        assert long_lived.proc.wait(15) == 81  # and the watchdog ended it
        long_lived.close()
        # The key holder itself: c is past its limit while the emulator can still unwrap it.
        h.stop_kh()
        h.clock.set(epochs.hard_limit(c, 0.0) + HOUR)
        # Offer the stale wrapped key of epoch c back to the key holder through the database.
        conn = sqlite3.connect(h.data_dir / DB_FILENAME)
        assert (
            conn.execute("SELECT COUNT(*) FROM epoch_keys WHERE epoch = ?", (c,)).fetchone()[0] == 0
        )
        conn.close()
        stale = _stale_row(h, c)
        assert kms(h).unwrap(VersionRef.decode(stale[1]), stale[2],
                             aead.aad("epoch-key", "test", c, stale[1]))  # fmt: skip
        conn = sqlite3.connect(h.data_dir / DB_FILENAME)
        conn.execute("INSERT INTO epoch_keys VALUES (?, ?, ?, ?, ?, 'pool', ?)", stale)
        conn.commit()
        conn.close()
        h.start_kh()
        status = kh_status(h)
        assert c not in status["held"]
        assert c + 1 in status["held"]
        assert status["lifetime_limit"] > h.clock.now()


_STALE: dict[int, tuple[Any, ...]] = {}


def _stale_row(h: Harness, e: int) -> tuple[Any, ...]:
    return _STALE[e]


@pytest.fixture(autouse=True)
def _remember_epoch_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a copy of every epoch row a test sees (an attacker's or operator's old copy)."""
    _STALE.clear()
    original = Bot.ok

    def ok(self: Bot, op: str, **kw: Any) -> Any:
        result = original(self, op, **kw)
        with contextlib.suppress(Exception):
            root = Path(self.proc.args[-1]) if isinstance(self.proc.args, list) else None
            if root is not None:
                conn = sqlite3.connect(f"file:{root / 'data' / DB_FILENAME}?mode=ro", uri=True)
                cols = "epoch, key_ref, wrapped_key, key_check, planned_start, created_at"
                for row in conn.execute(f"SELECT {cols} FROM epoch_keys"):  # noqa: S608
                    _STALE.setdefault(int(row[0]), (row[0], row[1], bytes(row[2]), *row[3:]))
                conn.close()
        return result

    monkeypatch.setattr(Bot, "ok", ok)


# ---------------------------------------------------------------------- AC-K5


@pytest.mark.parametrize("rotation", [False, True], ids=["rotation-off", "rotation-on"])
def test_ac_k5_no_recovery_after_key_destruction(tmp_path: Path, rotation: bool) -> None:
    with harness(tmp_path / "h") as h:
        h.start_kh()
        attacker = tmp_path / "attacker"
        attacker.mkdir()
        marker = "PURGED-IMAGE-PLAINTEXT-91ab"
        with bot(h) as b:
            b.ok("start")
            purged, _ = b.ok("store", user=UK, data=marker)
            kept, _ = b.ok("store", user=UK, data="kept image")
            c = b.ok("state")["current"]
            b.ok("backup")  # a set of epoch c that contains the image
            e_c = epoch_key(h, c)
            account, wrapped_user = db_rows(
                h, "SELECT u.account_id, k.wrapped_key FROM users u JOIN key_store k"
                " ON k.owner_id = u.account_id AND k.scope = 'user'")[0]  # fmt: skip
            g_c = aead.open_sealed(e_c, bytes(wrapped_user),
                                   kh_full_aad("user", c, user_aad(account, c)))  # fmt: skip
            (wrapped_image,) = db_rows(h, "SELECT wrapped_key FROM key_store WHERE owner_id = ?",
                                       purged)[0]  # fmt: skip
            k_p = aead.open_sealed(g_c, bytes(wrapped_image), image_aad(account, purged, c))
            # The database and WAL as they were before the purge.
            for name in (DB_FILENAME, DB_FILENAME + "-wal"):
                if (h.data_dir / name).exists():
                    shutil.copy2(h.data_dir / name, attacker / ("pre-" + name))
            b.ok("purge", user=UK, image=purged)
        older: list[bytes] = [e_c, g_c, k_p]
        for d in range(1, 8):
            if rotation and d == 2:
                kms(h).rotate()
            if d < 7:
                older.append(epoch_key(h, c + d))  # E_{c+d}, older than the final current
            roll_day(h, c + d)
            for path in (h.root / "backup" / "sets").glob("*.iibk"):
                shutil.copy2(path, attacker / path.name)  # every backup file ever written
        h.clock.set(epochs.destroyed_by(c, 0.0) + 120)
        with bot(h) as b:
            b.ok("start")
            assert b.ok("read", user=UK, image=kept) == "kept image"
            final = b.ok("state")["current"]
            assert final == c + 7
            # Memory dumps of the running key holder and bot (test hook): no older key.
            dumps = {"keyholder": memory_of(kh_status(h)["pid"]), "bot": memory_of(b.pid)}
        for name, dump in dumps.items():
            for key in older:
                assert key not in dump, name
        # The emulator refuses version c (destroyed); with the credential, nothing opens it.
        pre = sqlite3.connect(attacker / ("pre-" + DB_FILENAME))
        rows = pre.execute("SELECT epoch, key_ref, wrapped_key FROM epoch_keys").fetchall()
        candidates: list[tuple[int, bytes]] = []
        for e, ref, wrapped in rows:
            try:
                candidates.append(
                    (e, kms(h).unwrap(VersionRef.decode(ref), bytes(wrapped),
                                      aead.aad("epoch-key", "test", e, ref)))
                )  # fmt: skip
            except KmsRefusedError:
                assert e <= c + 1  # destroyed by now
        assert all(e != c for e, _ in candidates)
        for e, ref, wrapped in db_rows(h, "SELECT epoch, key_ref, wrapped_key FROM epoch_keys"):
            aad = aead.aad("epoch-key", "test", e, ref)
            candidates.append((e, kms(h).unwrap(VersionRef.decode(ref), bytes(wrapped), aad)))
        old_user_rows = pre.execute(
            "SELECT owner_id, generation, wrapped_key FROM key_store WHERE scope = 'user'"
        ).fetchall()
        image_rows = pre.execute(
            "SELECT generation, wrapped_key FROM key_store WHERE owner_id = ?", (purged,)
        ).fetchall()
        pre.close()
        for _, key in candidates:
            for owner, gen, wrapped in old_user_rows:
                for e2 in range(c - 1, final + 2):
                    with pytest.raises(aead.CryptoError):
                        aead.open_sealed(key, bytes(wrapped),
                                         kh_full_aad("user", e2, user_aad(owner, gen)))  # fmt: skip
            for gen, wrapped in image_rows:
                with pytest.raises(aead.CryptoError):
                    aead.open_sealed(key, bytes(wrapped), image_aad(account, purged, gen))
        # Every backup file: version c is destroyed; later sets no longer contain the image.
        for path in attacker.glob("*.iibk"):
            with path.open("rb") as handle:
                header = read_header(handle)
                try:
                    e_key = kms(h).unwrap(VersionRef.decode(header.epoch_key_ref),
                                          header.wrapped_epoch_key,
                                          aead.aad("epoch-key", "test", header.epoch,
                                                   header.epoch_key_ref))  # fmt: skip
                except KmsRefusedError:
                    continue
                assert header.epoch > c
                set_key = aead.open_sealed(
                    e_key, header.wrapped_set_key,
                    kh_full_aad("set", header.epoch, set_aad(header.set_id, header.epoch)),
                )  # fmt: skip
                with tempfile.TemporaryDirectory() as tmp:
                    extract_set(handle, header, set_key, Path(tmp))
                    snap = sqlite3.connect(Path(tmp) / "db.sqlite3")
                    assert snap.execute("SELECT COUNT(*) FROM key_store WHERE owner_id = ?",
                                        (purged,)).fetchone()[0] == 0  # fmt: skip
                    snap.close()
        for path in [*attacker.rglob("*"), *h.root.rglob("*")]:
            if path.is_file():
                assert marker.encode() not in path.read_bytes(), path


# ---------------------------------------------------------------------- AC-K6


def _limits_core(pid: int) -> str:
    for line in Path(f"/proc/{pid}/limits").read_text().splitlines():
        if line.startswith("Max core file size"):
            return " ".join(line.split()[4:6])
    return ""


def test_ac_k6_extraction_protection(h: Harness) -> None:
    pid = kh_status(h)["pid"]
    assert _limits_core(pid) == "0 0"
    status = kh_status(h)
    assert status["dontdump"] is True  # the key page is excluded from dumps
    assert h.kh_proc is not None
    h.kh_proc.send_signal(signal.SIGABRT)
    assert h.kh_proc.wait(10) == -signal.SIGABRT
    cores = [p for root in (REPO, h.root, Path.cwd()) for p in root.glob("core*") if p.is_file()]
    assert cores == []


_PROBE_TARGET = r"""
import sys, time
if sys.argv[1] == "harden":
    from image_inspector.keyholder.arena import harden_process
    harden_process()
print("ready", flush=True)
time.sleep(60)
"""
_PROBE_ATTACH = r"""
import ctypes, sys
libc = ctypes.CDLL(None, use_errno=True)
print(libc.ptrace(16, int(sys.argv[1]), 0, 0), ctypes.get_errno())
"""


@pytest.mark.skipif(os.geteuid() != 0, reason="needs root to start the probes as another user")
def test_ac_k6_non_root_ptrace_refused() -> None:
    """The key holder's mandatory hardening (the same function) blocks a non-root ptrace;
    the control shows the probe would otherwise succeed in this environment."""
    results = {}
    with tempfile.TemporaryDirectory() as tmp:
        os.chmod(tmp, 0o755)  # noqa: S103 - the unprivileged probes must reach their cwd
        for mode in ("control", "harden"):
            target = subprocess.Popen(  # noqa: S603
                [sys.executable, "-c", _PROBE_TARGET, mode], user=65534, group=65534, cwd=tmp,
                stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": str(REPO)},
            )  # fmt: skip
            try:
                assert target.stdout is not None
                assert target.stdout.readline().strip() == "ready"
                out = subprocess.run(  # noqa: S603
                    [sys.executable, "-c", _PROBE_ATTACH, str(target.pid)], user=65534,
                    group=65534, cwd=tmp, capture_output=True, text=True, check=True,
                )  # fmt: skip
                results[mode] = out.stdout.split()
            finally:
                target.kill()
                target.wait()
                if target.stdout is not None:
                    target.stdout.close()
            if mode == "harden":
                assert not list(Path(tmp).glob("core*"))
    assert results["control"][0] == "0"  # attach works on an ordinary process
    assert results["harden"] == ["-1", "1"]  # EPERM on a hardened one


# ---------------------------------------------------------------------- AC-K7


def _populate(b: Bot, users: int = 6, per_user: int = 3) -> dict[str, str]:
    expected = {}
    for u in range(users):
        for i in range(per_user):
            data = f"user {u} image {i}"
            image, _ = b.ok("store", user=f"{u:x}".rjust(64, "c"), data=data)
            expected[image] = data
    return expected


def _assert_whole_epoch(h: Harness, expected: dict[str, str], *, epoch_set: set[int]) -> int:
    with bot(h) as b:
        b.ok("start")
        state = b.ok("state")
        assert len(state["generations"]) == 1, state
        assert state["generations"][0] in epoch_set, state
        assert state["problems"] == [], state
        assert b.ok("read_all") == expected  # every item decrypts, none lost or duplicated
        return int(state["current"])


@pytest.mark.parametrize(
    "point",
    ["after_prepare", "after_pool_row", "begin", "mid_users", "after_ledger_key",
     "before_check", "before_commit", "after_commit"],
)  # fmt: skip
def test_ac_k7_bot_killed_at_each_roll_step(h: Harness, point: str) -> None:
    with bot(h) as b:
        b.ok("start")
        expected = _populate(b)
        c = b.ok("state")["current"]
    h.clock.set(start(c + 1) + 60)
    with bot(h) as b:
        b.ok("start")
        reply = b("roll", kill_at=point)
        assert reply == {"ok": False, "error": "exited", "code": 9}
    status = kh_status(h)
    if point != "after_commit":
        assert c in status["held"]  # E_c kept until the committed state has been read
    current = _assert_whole_epoch(h, expected, epoch_set={c, c + 1})
    assert current == (c + 1 if point == "after_commit" else c)
    assert kh_status(h)["roll"] is None
    if current == c:
        with bot(h) as b:  # the retry succeeds
            b.ok("start")
            assert b.ok("tick")["roll"] == "committed"
        assert _assert_whole_epoch(h, expected, epoch_set={c + 1}) == c + 1


def test_ac_k7_random_kill_points_including_mid_commit(h: Harness) -> None:
    import random

    rng = random.Random(20260101)  # noqa: S311 - test schedule
    with bot(h) as b:
        b.ok("start")
        expected = _populate(b, users=25, per_user=4)
        c = b.ok("state")["current"]
    epoch = c
    for trial in range(8):
        h.clock.set(start(epoch + 1) + 60 + trial)
        b = Bot(h)
        b.ok("start")
        assert b.proc.stdin is not None
        b.proc.stdin.write(json.dumps({"op": "roll"}) + "\n")
        b.proc.stdin.flush()
        time.sleep(rng.uniform(0.0, 0.25))
        b.kill()
        epoch = _assert_whole_epoch(h, expected, epoch_set={epoch, epoch + 1})
        assert kh_status(h)["roll"] is None
    assert epoch >= c


def test_ac_k7_key_holder_killed_during_roll(h: Harness) -> None:
    with bot(h) as b:
        b.ok("start")
        expected = _populate(b, users=2, per_user=2)
        c = b.ok("state")["current"]
    h.clock.set(start(c + 1) + 60)
    # Killed after phase 1: the bot's phase 2 cannot unwrap and rolls back; still epoch c.
    with bot(h) as b:
        b.ok("start")
        assert b.ok("kh", call="roll_prepare", args={"incoming": c + 1})
        h.stop_kh()
        assert not b("roll")["ok"]
    h.start_kh()  # KMS reachable: reload from the committed state (epoch c)
    assert _assert_whole_epoch(h, expected, epoch_set={c}) == c
    # Killed after the commit, before phase 3: the committed state decides (epoch c+1).
    with bot(h) as b:
        b.ok("start")
        assert b("roll", kill_at="after_commit")["code"] == 9
    h.stop_kh()
    h.start_kh()
    assert kh_status(h)["held"][0] == c + 1
    assert _assert_whole_epoch(h, expected, epoch_set={c + 1}) == c + 1


def test_ac_k7_disk_full_during_commit(h: Harness) -> None:
    from tests.kh_harness import open_storage

    db, st = open_storage(h)
    try:
        for i in range(60):
            st.vault.store_image(  # type: ignore[attr-defined]
                UK, source="photo", fmt=None, width=None, height=None,
                original=f"image {i}".encode(), prepared=b"p", thumb=b"t",
            )  # fmt: skip
        c = st.keys.current_epoch()  # type: ignore[attr-defined]
        conn = db.connection  # type: ignore[attr-defined]
        conn.execute("VACUUM")  # no free pages left: the roll's new rows need new pages
        pages = conn.execute("PRAGMA page_count").fetchone()[0]
        conn.execute(f"PRAGMA max_page_count = {pages}")
        h.clock.set(start(c + 1) + 60)
        with pytest.raises(sqlite3.OperationalError, match="full"):
            st.roll_now()  # type: ignore[attr-defined]
        assert st.keys.current_epoch() == c  # type: ignore[attr-defined]
        assert st.keys.invariant_problems() == []  # type: ignore[attr-defined]
        assert kh_status(h)["current"] == c
        assert kh_status(h)["roll"] is None
        conn.execute("PRAGMA max_page_count = 1073741823")
        assert st.roll_now().outcome == "committed"  # type: ignore[attr-defined]
        assert st.vault.count_images(UK) == (60, 0)  # type: ignore[attr-defined]
        for info in st.vault.list_images(UK, deleted=False):  # type: ignore[attr-defined]
            assert st.vault.read_blob(UK, info.id, "original").startswith(b"image ")  # type: ignore[attr-defined]
    finally:
        db.close()  # type: ignore[attr-defined]


# ---------------------------------------------------------------------- AC-K8


def test_ac_k8_partial_database_update(h: Harness) -> None:
    with bot(h) as b:
        b.ok("start")
        good, _ = b.ok("store", user=UK, data="good")
        bad, _ = b.ok("store", user=UK, data="bad")
        c = b.ok("state")["current"]
    roll_day(h, c + 1)
    # A hand-copied database: a row of the older generation and a retired epoch row come
    # back; one wrapped row is corrupted.
    stale = _STALE[c]
    conn = sqlite3.connect(h.data_dir / DB_FILENAME)
    conn.execute("INSERT INTO epoch_keys VALUES (?, ?, ?, ?, ?, 'pool', ?)", stale)
    conn.execute(
        "INSERT INTO key_store (scope, owner_id, user_key, wrapped_key, generation, epoch,"
        " created_at) VALUES ('image', ?, ?, ?, ?, ?, 0)",
        (good, UK, b"\1" * 60, c, c),
    )
    conn.execute("UPDATE key_store SET wrapped_key = zeroblob(60) WHERE owner_id = ?", (bad,))
    conn.commit()
    conn.close()
    with bot(h) as b:
        report = b.ok("start")
        assert "wrapped keys of another generation" in report["problems"]
        assert "retired epoch rows" in report["problems"]
        assert "invariant_violation" in kinds(b.alerts)
        assert b.ok("read", user=UK, image=good) == "good"
        reply = b("read", user=UK, image=bad)
        assert not reply["ok"]
        assert "damaged" in reply["message"]
        # Repair roll while the epoch is loadable.
        h.clock.set(start(c + 2) + 60)
        tick = b.ok("tick")
        assert tick["roll"] == "committed"
        assert tick["damaged"] >= 1
        assert "damaged_keys" in kinds(b.alerts)
        assert b.ok("state")["problems"] == ["images without a key of the current generation"]
        assert b.ok("read", user=UK, image=good) == "good"
        assert not b("read", user=UK, image=bad)["ok"]
    alerts_text = h.logs()
    assert "bad" not in [json.loads(x).get("kind") for x in alerts_text.splitlines()
                         if x.startswith("{")]  # fmt: skip


# ---------------------------------------------------------------------- AC-K9


@pytest.mark.parametrize("fault", ["crash", "bad_check", "takeover"])
def test_ac_k9_handover_failure_old_process_keeps_serving(h: Harness, fault: str) -> None:
    with bot(h) as b:
        b.ok("start")
        image, _ = b.ok("store", user=UK, data="history")
        c = b.ok("state")["current"]
    client = h.client()
    client.hello()
    client.call("test_fault", fault=fault)
    pid = kh_status(h)["pid"]
    assert client.handover() is False
    assert kh_status(h)["pid"] == pid
    with bot(h) as b:
        b.ok("start")
        assert b.ok("read", user=UK, image=image) == "history"
    # Retried hourly (with an alert each time) once the daily recycling is due.
    before = h.logs().count('"handover_failed"')
    h.clock.set(h.clock.now() + DAY)
    wait_until(lambda: h.logs().count('"handover_failed"') > before, "hand-over retry")
    first = h.logs().count('"handover_failed"')
    h.clock.set(h.clock.now() + HOUR)
    wait_until(lambda: h.logs().count('"handover_failed"') > first, "hourly retry")
    assert kh_status(h)["pid"] == pid
    # It exits at its hard limit.
    h.clock.set(epochs.hard_limit(c, 0.0))
    assert h.kh_proc is not None
    assert h.kh_proc.wait(15) == 81


def test_ac_k9_handover_after_failed_and_committed_roll(h: Harness) -> None:
    with bot(h) as b:
        b.ok("start")
        image, _ = b.ok("store", user=UK, data="history")
        c = b.ok("state")["current"]
    h.clock.set(start(c + 1) + 60)
    with bot(h) as b:  # a failed roll (killed before commit), aborted at the next start
        b.ok("start")
        assert b("roll", kill_at="before_commit")["code"] == 9
    with bot(h) as b:
        b.ok("start")
        assert b.ok("state")["current"] == c
    client = h.client()
    client.hello()
    old = kh_status(h)["pid"]
    assert client.handover() is True  # the still-current key is handed over
    wait_until(lambda: not alive(old), "old key holder to exit")
    assert c in kh_status(h)["held"]
    with bot(h) as b:
        b.ok("start")
        assert b.ok("read", user=UK, image=image) == "history"  # history stays readable
        assert b.ok("tick")["roll"] == "committed"
    wait_until(lambda: c not in kh_status(h)["held"], "retired key dropped")


# ---------------------------------------------------------------------- AC-K10


def _restore(h: Harness, *args: str) -> subprocess.CompletedProcess[str]:
    env = h.env(BACKUP_DIR=str(h.root / "backup"), OFFSITE_DIR=str(h.root / "offsite"))
    return subprocess.run(  # noqa: S603
        [sys.executable, "-m", "image_inspector.storage.restore", *args],
        env=env, capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip


def test_ac_k10_restore_sets_of_every_retained_epoch(h: Harness, tmp_path: Path) -> None:
    with bot(h) as b:
        b.ok("start")
        kept, _ = b.ok("store", user=UK, data="kept")
        purged, _ = b.ok("store", user=UK, data="PURGED-AFTER-SET")
        c0 = b.ok("state")["current"]
        b.ok("backup")
    sets: dict[int, str] = {}
    sets_dir = h.root / "backup" / "sets"
    aside = tmp_path / "aside"
    aside.mkdir()

    def record() -> None:
        for path in sets_dir.glob("*.iibk"):
            with path.open("rb") as handle:
                sets[read_header(handle).epoch] = path.name
            shutil.copy2(path, aside / path.name)

    record()
    for d in range(1, 7):
        if d == 2:
            with bot(h) as b:  # purged after the sets of c0 and c0+1 were taken
                b.ok("start")
                b.ok("purge", user=UK, image=purged)
        roll_day(h, c0 + d)
        record()
    c = c0 + 6
    expired_epoch = c0
    retained = list(range(c - 5, c + 1))
    assert all(e in sets for e in retained)
    assert not (sets_dir / sets[expired_epoch]).exists()  # expired locally by the verifier
    h.stop_kh()  # restore uses only the KMS: a fresh key holder has no keys in memory
    offsite_names = {p.name for p in (h.root / "offsite").glob("*.iibk")}
    assert {sets[e] for e in retained} <= offsite_names, (sets, offsite_names, c0)
    for e in retained:
        for source in ("local", "offsite"):
            name = sets[e]
            if source == "local":
                args = ["--set", str(sets_dir / name)]
                with _hidden(h.root / "offsite" / name):
                    out = _restore(h, *args)
            else:
                with _hidden(sets_dir / name):
                    out = _restore(h, "--offsite", name)
            assert out.returncode == 0, (e, source, out.stderr)
            assert f"restored epoch {e} into epoch {c}" in out.stdout
            gens = db_rows(h, "SELECT DISTINCT generation FROM key_store")
            assert gens == [(c,)]
            assert db_rows(h, "SELECT COUNT(*) FROM images WHERE id = ?", purged) == [(0,)]
            assert db_rows(h, "SELECT COUNT(*) FROM key_store WHERE owner_id = ?", purged) == [(0,)]
            for name2 in (DB_FILENAME, DB_FILENAME + "-wal"):
                p = h.data_dir / name2
                assert not p.exists() or b"PURGED-AFTER-SET" not in p.read_bytes()
    assert not list((h.root / "backup" / ".staging").glob("*")) if (
        h.root / "backup" / ".staging").exists() else True  # fmt: skip
    # The expired set is refused, from a copy kept aside.
    out = _restore(h, "--set", str(aside / sets[expired_epoch]))
    assert out.returncode == 3
    assert "expired" in out.stderr
    # KMS unreachable: refused with a clear message.
    h.stop_kms()
    out = _restore(h, "--set", str(sets_dir / sets[c]))
    assert out.returncode == 3
    assert "KMS unreachable" in out.stderr
    h.start_kms()
    h.start_kh()
    with bot(h) as b:
        b.ok("start")
        assert b.ok("read", user=UK, image=kept) == "kept"
        assert b.ok("state")["problems"] == []


@contextlib.contextmanager
def _hidden(path: Path) -> Iterator[None]:
    """Make one copy unavailable, so the restore uses only the other location."""
    moved = path.with_name(path.name + ".hidden")
    os.replace(path, moved)
    try:
        yield
    finally:
        os.replace(moved, path)


# ---------------------------------------------------------------------- AC-K11


def test_ac_k11_persistent_roll_failure(h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.kh_harness import open_storage

    sent: list[tuple[str, float]] = []
    monkeypatch.setattr(
        "image_inspector.storage.secure.alert", lambda kind: sent.append((kind, h.clock.now()))
    )

    def fail(point: str) -> None:
        if point == "before_commit":
            raise RuntimeError("injected roll failure")

    db, st = open_storage(h, roll_fault=fail)
    try:
        image, _ = st.vault.store_image(  # type: ignore[attr-defined]
            UK, source="photo", fmt=None, width=None, height=None,
            original=b"still current", prepared=b"p", thumb=b"t",
        )  # fmt: skip
        c = st.keys.current_epoch()  # type: ignore[attr-defined]
        t = start(c + 1)
        while t < epochs.hard_limit(c, 0.0) - 60:
            h.clock.set(t)
            report = st.tick()  # type: ignore[attr-defined]
            assert report.roll is None
            assert report.backup is None
            assert st.keys.current_epoch() == c  # type: ignore[attr-defined]
            t += 15 * 60
        st.keys.clear_cache()  # type: ignore[attr-defined]
        assert st.vault.read_blob(UK, image, "original") == b"still current"  # type: ignore[attr-defined]
    finally:
        db.close()  # type: ignore[attr-defined]
    rolls = [(k, at - start(c)) for k, at in sent if k in ("roll_failed", "roll_escalation")]
    assert rolls[0] == ("roll_failed", DAY)
    assert [at for _, at in rolls[:4]] == [DAY, 2 * DAY, 3 * DAY, 4 * DAY]
    escalations = [at for k, at in rolls if at >= 5 * DAY]
    assert escalations[0] == 5 * DAY
    assert all(b - a == 6 * HOUR for a, b in itertools.pairwise(escalations))
    assert {k for k, at in rolls if at > 5 * DAY} == {"roll_escalation"}
    # At S_c + 6 days the key is dropped; by S_c + 7 days its version is destroyed. The
    # deadline is never extended.
    pid = kh_status(h)["pid"]  # after the daily recycling, a successor serves
    assert kh_status(h)["lifetime_limit"] == epochs.hard_limit(c, 0.0)
    h.clock.set(epochs.hard_limit(c, 0.0))
    wait_until(lambda: not alive(pid), "key holder to exit at its hard limit")
    assert '"reason": "lifetime"' in h.logs() or '"reason":"lifetime"' in h.logs()
    h.clock.set(epochs.destroyed_by(c, 0.0))
    with pytest.raises(KmsRefusedError):
        epoch_key(h, c)
    versions = sorted(kms_versions(h), key=lambda v: v["destroy_at"])
    assert versions[0]["destroy_at"] == epochs.destroy_at(c, 0.0)
    assert versions[0]["state"] == "destroyed"


# Unused imports kept explicit for readers of the AC table.
_ = (ctypes, KmsUnavailableError, LEDGER_MAC_AAD)
