"""Off-site backup target: the interface, and a local stand-in for development and tests.

The approved design (Plan §8.5) requires an off-site target whose **storage side** enforces
each object's expiry (lifecycle rule or object expiry at ``S_e + 6 days``) and keeps no
versioned, soft-deleted or replicated copies past it. The concrete provider is chosen in
P15 (``OPERATIONS.md``). :class:`DirectoryOffsite` emulates that contract on a directory:
every object is written with its expiry, and **every** access (list, get, put, enforce)
first removes expired objects, whoever makes it, so an expired object is never returned
even if this service never asked for its deletion. It is not a production target.
"""

import contextlib
import json
import os
import re
from pathlib import Path
from typing import Final, Protocol

from image_inspector.clock import Clock
from image_inspector.errors import StorageError

_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{32}\.iibk$")


class OffsiteUnavailableError(StorageError):
    """The off-site target cannot be reached."""


class OffsiteStore(Protocol):
    def put(self, name: str, data: bytes, expires_at: float) -> None: ...
    def get(self, name: str) -> bytes: ...
    def list(self) -> dict[str, float]: ...
    def delete(self, name: str) -> bool: ...


def _check(name: str) -> None:
    if not _NAME_RE.match(name):
        raise StorageError("invalid object name")


class DirectoryOffsite:
    def __init__(self, root: Path, clock: Clock) -> None:
        self._root = root
        self._clock = clock

    @property
    def root(self) -> Path:
        return self._root

    def _ensure(self) -> None:
        if not self._root.exists():
            raise OffsiteUnavailableError("off-site target unreachable")

    def enforce(self) -> int:
        """Storage-side lifecycle: delete every object past its expiry."""
        self._ensure()
        now = self._clock.now()
        removed = 0
        for meta in self._root.glob("*.meta"):
            try:
                expires = float(json.loads(meta.read_text(encoding="ascii"))["expires_at"])
            except (OSError, ValueError, KeyError, TypeError):
                expires = 0.0  # unreadable metadata: treated as expired
            if now >= expires:
                with contextlib.suppress(FileNotFoundError):
                    (self._root / meta.name.removesuffix(".meta")).unlink()
                meta.unlink(missing_ok=True)
                removed += 1
        for obj in self._root.glob("*.iibk"):
            if not obj.with_name(obj.name + ".meta").exists():
                obj.unlink(missing_ok=True)  # no expiry recorded: never kept
                removed += 1
        return removed

    def put(self, name: str, data: bytes, expires_at: float) -> None:
        _check(name)
        self.enforce()
        if expires_at <= self._clock.now():
            raise StorageError("object would already be expired")
        for target, payload in (
            (self._root / (name + ".meta"), json.dumps({"expires_at": expires_at}).encode()),
            (self._root / name, data),
        ):
            tmp = target.with_name(target.name + ".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, target)

    def get(self, name: str) -> bytes:
        _check(name)
        self.enforce()
        try:
            return (self._root / name).read_bytes()
        except FileNotFoundError:
            raise StorageError("object not found") from None

    def list(self) -> dict[str, float]:
        self.enforce()
        out: dict[str, float] = {}
        for meta in self._root.glob("*.meta"):
            name = meta.name.removesuffix(".meta")
            if _NAME_RE.match(name) and (self._root / name).exists():
                out[name] = float(json.loads(meta.read_text(encoding="ascii"))["expires_at"])
        return out

    def delete(self, name: str) -> bool:
        _check(name)
        self._ensure()
        existed = (self._root / name).exists()
        (self._root / name).unlink(missing_ok=True)
        (self._root / (name + ".meta")).unlink(missing_ok=True)
        return existed
