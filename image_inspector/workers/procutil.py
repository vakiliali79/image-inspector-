"""Linux process inspection through ``/proc`` and ``prctl`` (worker supervision).

Liveness is always checked against the process **start time** (``/proc/<pid>/stat``
field 22), so a reused PID is never mistaken for the original process. A zombie
(state ``Z``/``X``) has terminated and only awaits reaping by its parent or
subreaper; it is reported as not alive.

Everything here is Linux-only. Workers are supported on Linux only (ARCHITECTURE §11.3).
"""

import ctypes
import os
import signal
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final

PROC: Final[Path] = Path("/proc")
PR_SET_PDEATHSIG: Final[int] = 1
PR_SET_CHILD_SUBREAPER: Final[int] = 36
_DEAD_STATES: Final[frozenset[str]] = frozenset({"Z", "X", "x"})


@dataclass(frozen=True, slots=True)
class ProcStat:
    pid: int
    state: str
    ppid: int
    pgid: int
    sid: int
    start_time: int  # clock ticks since boot


def parse_stat(text: str) -> ProcStat:
    """Parse the content of ``/proc/<pid>/stat``.

    The command name (field 2) is in parentheses and may contain spaces or ``)``, so
    the remaining fields are taken after the *last* ``)``.
    """
    pid_part, _, _ = text.partition(" (")
    rest = text[text.rindex(")") + 2 :].split()
    # rest[0] is field 3 (state); field N is rest[N - 3].
    return ProcStat(
        pid=int(pid_part),
        state=rest[0],
        ppid=int(rest[1]),
        pgid=int(rest[2]),
        sid=int(rest[3]),
        start_time=int(rest[19]),
    )


def read_stat(pid: int) -> ProcStat | None:
    try:
        return parse_stat((PROC / str(pid) / "stat").read_text(encoding="ascii", errors="replace"))
    except (FileNotFoundError, ProcessLookupError, ValueError, IndexError):
        return None
    except OSError:
        return None


def iter_pids() -> Iterator[int]:
    for entry in os.scandir(PROC):
        if entry.name.isdigit():
            yield int(entry.name)


def read_rss_bytes(pid: int) -> int:
    try:
        with (PROC / str(pid) / "status").open(encoding="ascii", errors="replace") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return 0
    return 0


def read_exe(pid: int) -> str | None:
    try:
        return os.readlink(PROC / str(pid) / "exe")
    except OSError:
        return None


class ProcessInspector:
    """Reads process state. Injectable, so tests can simulate states (for example ``D``)."""

    def stat(self, pid: int) -> ProcStat | None:
        return read_stat(pid)

    def group_members(self, pgid: int) -> list[ProcStat]:
        """Live (non-zombie) processes whose process group is `pgid`."""
        members = []
        for pid in iter_pids():
            st = read_stat(pid)
            if st is not None and st.pgid == pgid and st.state not in _DEAD_STATES:
                members.append(st)
        return members

    def group_rss_bytes(self, pgid: int) -> int:
        return sum(read_rss_bytes(st.pid) for st in self.group_members(pgid))

    def is_alive(self, pid: int, start_time: int) -> bool:
        st = self.stat(pid)
        return st is not None and st.start_time == start_time and st.state not in _DEAD_STATES

    def exe(self, pid: int) -> str | None:
        return read_exe(pid)


def kill_group(pgid: int, sig: int) -> bool:
    """Send `sig` to process group `pgid`. Never signals our own group or pgid <= 1.

    Returns False if the group no longer exists.
    """
    if pgid <= 1 or pgid == os.getpgid(0):
        raise ValueError("refusing to signal an invalid or own process group")
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        return False
    return True


def _libc() -> ctypes.CDLL:
    return ctypes.CDLL(None, use_errno=True)


def set_pdeathsig(sig: int = signal.SIGKILL) -> None:
    if _libc().prctl(PR_SET_PDEATHSIG, int(sig), 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_PDEATHSIG) failed")


def set_child_subreaper() -> None:
    """Make this process the reaper of orphaned descendants (used by test harnesses)."""
    if _libc().prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_CHILD_SUBREAPER) failed")


def own_start_time() -> int:
    st = read_stat(os.getpid())
    if st is None:
        raise OSError("cannot read /proc/self/stat")
    return st.start_time
