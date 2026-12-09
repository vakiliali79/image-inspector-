"""Encrypted blob files under ``DATA_DIR/blobs`` (Plan §7.2).

Blobs hold only AES-GCM ciphertext. Names are random IDs (never user input or
``user_key``) in a two-level fan-out; files are ``0600``, directories ``0700``; writes are
atomic (temp file, fsync, rename, directory fsync) and reads refuse symlinks.
"""

import contextlib
import os
import re
import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import Final

from image_inspector.errors import StorageError

BLOBS_DIRNAME: Final[str] = "blobs"
_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{32}$")
MAX_BLOB_BYTES: Final[int] = 64 * 1024 * 1024


def new_blob_id() -> str:
    return secrets.token_hex(16)


def _check_id(blob_id: str) -> None:
    if not _ID_RE.match(blob_id):
        raise StorageError("invalid blob id")


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class BlobStore:
    def __init__(self, root: Path) -> None:
        self._root = root

    @property
    def root(self) -> Path:
        return self._root

    def open(self) -> None:
        self._root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self._root.is_symlink():
            raise StorageError("blob directory must not be a symlink")
        os.chmod(self._root, 0o700)

    def _path(self, blob_id: str) -> Path:
        _check_id(blob_id)
        return self._root / blob_id[:2] / blob_id[2:4] / blob_id

    def put(self, blob_id: str, data: bytes) -> int:
        """Write ``data`` (ciphertext) atomically; return its size."""
        if len(data) > MAX_BLOB_BYTES:
            raise StorageError("blob too large")
        path = self._path(blob_id)
        for parent in (path.parent.parent, path.parent):
            with contextlib.suppress(FileExistsError):
                parent.mkdir(mode=0o700)
        tmp = path.with_name(f".{blob_id}.{secrets.token_hex(4)}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
            _fsync_dir(path.parent)
        except OSError:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise StorageError("blob write failed") from None
        return len(data)

    def get(self, blob_id: str) -> bytes:
        path = self._path(blob_id)
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            raise StorageError("blob missing") from None
        except OSError:
            raise StorageError("blob unreadable") from None
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(MAX_BLOB_BYTES + 1)
        if len(data) > MAX_BLOB_BYTES:
            raise StorageError("blob too large")
        return data

    def exists(self, blob_id: str) -> bool:
        return self._path(blob_id).exists()

    def delete(self, blob_id: str) -> bool:
        path = self._path(blob_id)
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        with contextlib.suppress(OSError):
            _fsync_dir(path.parent)
        return True

    def ids(self) -> Iterator[str]:
        """Every stored blob ID (temporary files are not listed)."""
        if not self._root.exists():
            return
        for first in sorted(self._root.iterdir()):
            if not first.is_dir() or first.is_symlink():
                continue
            for second in sorted(first.iterdir()):
                if not second.is_dir() or second.is_symlink():
                    continue
                for entry in sorted(second.iterdir()):
                    if _ID_RE.match(entry.name):
                        yield entry.name

    def remove_temporaries(self) -> int:
        """Remove interrupted writes (``.*.tmp``) left by a crash."""
        removed = 0
        if not self._root.exists():
            return 0
        for entry in self._root.glob("*/*/.*.tmp"):
            with contextlib.suppress(OSError):
                entry.unlink()
                removed += 1
        return removed
