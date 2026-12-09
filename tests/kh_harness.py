"""Real-process harness: KMS emulator + key holder on one simulated file clock.

Used by the P7 key-management tests (Plan §8.7: "real processes, the emulator and a
fake clock"). Everything runs under the test profile with ``test-`` credentials.
"""

import contextlib
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from image_inspector.clock import TEST_CLOCK_ENV, FileClock
from image_inspector.keyholder.client import KeyHolderClient

TEST_KMS_CREDENTIAL = "test-kms-credential-0123456789"
# 2026-01-01T00:00:00Z: an epoch boundary for ROLL_TIME_UTC=00:00.
T0 = 1_767_225_600.0
DAY = 86_400.0


@dataclass
class Harness:
    root: Path
    clock: FileClock
    data_dir: Path
    kms_socket: Path
    kh_socket: Path
    kms_state: Path
    destroy_delay: float = 0.0
    fail_destroy: bool = False
    kms_proc: subprocess.Popen[bytes] | None = None
    kh_proc: subprocess.Popen[bytes] | None = None
    extra_env: dict[str, str] = field(default_factory=dict)
    log_files: list[Path] = field(default_factory=list)

    def env(self, **overrides: str) -> dict[str, str]:
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(self.root),
            "PYTHONPATH": os.pathsep.join(sys.path),
            "APP_ENV": "test",
            "LOG_FORMAT": "json",
            "LOG_LEVEL": "INFO",
            "DATA_DIR": str(self.data_dir),
            "KEYHOLDER_SOCKET": str(self.kh_socket),
            "KMS_EMULATOR_SOCKET": str(self.kms_socket),
            "KMS_CREDENTIAL": TEST_KMS_CREDENTIAL,
            "ROLL_TIME_UTC": "00:00",
            TEST_CLOCK_ENV: str(self.clock.path),
        }
        env.update(self.extra_env)
        env.update(overrides)
        return env

    def _log(self, name: str) -> int:
        path = self.root / f"{name}.{len(self.log_files)}.log"
        self.log_files.append(path)
        return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)

    def logs(self) -> str:
        return "".join(p.read_text(errors="replace") for p in self.log_files if p.exists())

    # ------------------------------------------------------------------ KMS emulator

    def kms_args(self) -> list[str]:
        args = [
            sys.executable, "-m", "image_inspector.kms.emulator",
            "--state-dir", str(self.kms_state), "--socket", str(self.kms_socket),
            "--profile", "test", "--destroy-delay-seconds", str(self.destroy_delay),
        ]  # fmt: skip
        if self.fail_destroy:
            args.append("--fail-destroy")
        return args

    def init_kms(self) -> None:
        subprocess.run([*self.kms_args(), "--init"], env=self.env(), check=True)  # noqa: S603

    def start_kms(self) -> None:
        _stop(self.kms_proc)
        with contextlib.suppress(FileNotFoundError):
            self.kms_socket.unlink()
        fd = self._log("kms")
        self.kms_proc = subprocess.Popen(  # noqa: S603
            self.kms_args(), env=self.env(), stdout=fd, stderr=fd
        )
        os.close(fd)
        _wait_for(lambda: self.kms_socket.exists(), "KMS emulator socket")

    def stop_kms(self) -> None:
        _stop(self.kms_proc)
        self.kms_proc = None

    # ------------------------------------------------------------------ key holder

    def start_kh(self, **env: str) -> subprocess.Popen[bytes]:
        _stop(self.kh_proc)  # reap an earlier one (it may have handed over and exited)
        with contextlib.suppress(FileNotFoundError):
            self.kh_socket.unlink()
        fd = self._log("kh")
        self.kh_proc = subprocess.Popen(
            [sys.executable, "-m", "image_inspector.keyholder"],
            env=self.env(**env),
            stdout=fd,
            stderr=fd,
        )
        os.close(fd)
        proc = self.kh_proc
        _wait_for(lambda: self.kh_socket.exists() or proc.poll() is not None, "key holder")
        return proc

    def stop_kh(self) -> None:
        _stop(self.kh_proc)
        self.kh_proc = None

    def client(self) -> KeyHolderClient:
        return KeyHolderClient(str(self.kh_socket), timeout=10.0)

    def kh_pid(self) -> int:
        return int(self.client().status()["pid"])

    def close(self) -> None:
        self.stop_kh()
        self.stop_kms()
        # Successors are not children of the harness: stop whoever holds the socket.
        with contextlib.suppress(Exception):
            pid = KeyHolderClient(str(self.kh_socket), timeout=1.0).call("status")["pid"]
            os.kill(int(pid), signal.SIGTERM)


def _wait_for(predicate: "object", what: str, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():  # type: ignore[operator]
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


def wait_until(predicate: "object", what: str, timeout: float = 15.0) -> None:
    _wait_for(predicate, what, timeout)


def _stop(proc: subprocess.Popen[bytes] | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


@contextlib.contextmanager
def harness(
    root: Path,
    *,
    start: float = T0 + 3600.0,
    destroy_delay: float = 0.0,
    fail_destroy: bool = False,
) -> Iterator[Harness]:
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    clock = FileClock(root / "clock")
    clock.set(start)
    # AF_UNIX paths are limited to ~107 bytes: keep sockets in a short directory.
    sockdir = Path(f"/tmp/iik-{os.getpid()}-{time.monotonic_ns() % 10**9}")
    sockdir.mkdir(mode=0o700)
    h = Harness(
        root=root,
        clock=clock,
        data_dir=root / "data",
        kms_socket=sockdir / "kms.sock",
        kh_socket=sockdir / "kh" / "kh.sock",
        kms_state=root / "kms",
        destroy_delay=destroy_delay,
        fail_destroy=fail_destroy,
    )
    h.data_dir.mkdir(mode=0o700)
    try:
        h.init_kms()
        h.start_kms()
        yield h
    finally:
        h.close()
        for p in sorted(sockdir.rglob("*"), reverse=True):
            with contextlib.suppress(OSError):
                p.unlink() if not p.is_dir() else p.rmdir()
        with contextlib.suppress(OSError):
            sockdir.rmdir()


def open_storage(h: Harness, *, start: bool = True, **kwargs: object) -> "tuple[object, object]":
    """A bot-side Database + SecureStorage on the harness directories (same process)."""
    from image_inspector.storage.db import DB_FILENAME, Database
    from image_inspector.storage.secure import SecureStorage

    db = Database(h.data_dir / DB_FILENAME, backup_dir=h.root / "backup" / "pre-migration")
    db.open()
    storage = SecureStorage(
        conn=db.connection,
        clock=h.clock,
        kh=h.client(),
        data_dir=h.data_dir,
        backup_dir=h.root / "backup",
        offsite_dir=h.root / "offsite",
        roll_offset=0.0,
        app_env="test",
        **kwargs,  # type: ignore[arg-type]
    )
    (h.root / "offsite").mkdir(mode=0o700, exist_ok=True)
    if start:
        storage.start()
    return db, storage
