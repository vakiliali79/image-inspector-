"""Process hardening and the locked key arena of the key holder (Plan §7.3).

* Core dumps are disabled (``RLIMIT_CORE = 0``) and the process is marked non-dumpable
  (``PR_SET_DUMPABLE = 0``, which also blocks ``ptrace`` by non-root processes). Both are
  mandatory: start-up fails if either cannot be applied.
* Epoch keys live in one anonymous memory page, excluded from core dumps
  (``MADV_DONTDUMP``) and locked in RAM (``mlock``) where the platform allows; whether
  locking succeeded is reported, not assumed.
* Dropping a key overwrites its slot. Copies made by the cryptography library while a
  key is in use cannot be wiped from Python; process exit is what removes them, which is
  why the process is recycled daily and has a hard lifetime limit.
"""

import ctypes
import mmap
import resource
from typing import Final

from image_inspector.errors import InspectorError

SLOT_BYTES: Final[int] = 32
SLOTS: Final[int] = 64
_PR_SET_DUMPABLE: Final[int] = 4
_PR_GET_DUMPABLE: Final[int] = 3


class HardeningError(InspectorError):
    """A mandatory process protection could not be applied."""


def harden_process() -> None:
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        raise HardeningError("cannot mark the process non-dumpable")
    if libc.prctl(_PR_GET_DUMPABLE, 0, 0, 0, 0) != 0:
        raise HardeningError("process is still dumpable")
    if resource.getrlimit(resource.RLIMIT_CORE) != (0, 0):
        raise HardeningError("core dumps are still enabled")


class KeyArena:
    """Fixed slots of 32 bytes in one locked, dump-excluded anonymous page."""

    def __init__(self) -> None:
        self._mem = mmap.mmap(-1, max(mmap.PAGESIZE, SLOTS * SLOT_BYTES))
        self.dontdump = False
        self.locked = False
        try:
            self._mem.madvise(mmap.MADV_DONTDUMP)
            self.dontdump = True
        except (AttributeError, OSError):
            self.dontdump = False
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            address = ctypes.addressof(ctypes.c_char.from_buffer(self._mem))
            self.locked = libc.mlock(ctypes.c_void_p(address), ctypes.c_size_t(len(self._mem))) == 0
        except (AttributeError, OSError, TypeError):
            self.locked = False
        self._free = list(range(SLOTS))

    def store(self, key: bytes) -> int:
        if len(key) != SLOT_BYTES:
            raise ValueError("invalid key length")
        if not self._free:
            raise HardeningError("key arena full")
        slot = self._free.pop(0)
        self._mem[slot * SLOT_BYTES : (slot + 1) * SLOT_BYTES] = key
        return slot

    def load(self, slot: int) -> bytes:
        return bytes(self._mem[slot * SLOT_BYTES : (slot + 1) * SLOT_BYTES])

    def drop(self, slot: int) -> None:
        self._mem[slot * SLOT_BYTES : (slot + 1) * SLOT_BYTES] = b"\x00" * SLOT_BYTES
        if slot not in self._free:
            self._free.append(slot)
