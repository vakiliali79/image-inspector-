"""Startup recovery sweep for stale worker process groups (ARCHITECTURE §11.3, L4).

At start-up, before new workers start, every ``<TEMP_ROOT>/workers/*/pgid`` record left
by a previous run is read. A recorded group is killed only if it can be attributed to
that earlier worker:

* if a process with PID == PGID (the group leader) is alive, its start time and
  executable must match the record; otherwise the PGID now belongs to an unrelated
  process and the record is ignored;
* if the leader is gone, the remaining members (for example orphaned helpers) are
  killed. While any member exists, Linux does not reuse the PGID as another process's
  PID, so no unrelated group can carry it.

This is **recovery only**. It never counts as bot-death containment (L2/L3).
"""

import json
import logging
import os
import signal
from pathlib import Path
from typing import Final

from image_inspector.log_fields import IntField
from image_inspector.logging_setup import declare_event, log_event
from image_inspector.workers.procutil import ProcessInspector, kill_group

logger = logging.getLogger(__name__)
_MAX_RECORD_BYTES: Final[int] = 4096
_DEAD: Final[frozenset[str]] = frozenset({"Z", "X", "x"})

declare_event(
    "worker_recovery_sweep",
    records=IntField(0, 100_000),
    groups_killed=IntField(0, 100_000),
    ignored=IntField(0, 100_000),
)


def _read_record(path: Path) -> dict[str, object] | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(_MAX_RECORD_BYTES + 1)
    except OSError:
        return None
    if len(data) > _MAX_RECORD_BYTES:
        return None
    try:
        record = json.loads(data.decode("ascii"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    for key in ("pgid", "pid", "start_time"):
        if type(record.get(key)) is not int:
            return None
    exe = record.get("exe")
    if exe is not None and type(exe) is not str:
        return None
    return record


def recovery_sweep(workers_dir: Path, inspector: ProcessInspector) -> tuple[int, int, int]:
    """Kill attributable stale worker groups. Returns (records, groups killed, ignored).

    Records are not deleted here; the caller purges the workers directory afterwards.
    """
    records = killed = ignored = 0
    own_pgid = os.getpgid(0)
    try:
        entries = list(os.scandir(workers_dir))
    except FileNotFoundError:
        entries = []
    for entry in entries:
        if not entry.is_dir(follow_symlinks=False):
            continue
        record = _read_record(Path(entry.path) / "pgid")
        if record is None:
            continue
        records += 1
        pgid = int(record["pgid"])  # type: ignore[call-overload]
        start_time = int(record["start_time"])  # type: ignore[call-overload]
        if pgid <= 1 or pgid == own_pgid or pgid != record["pid"]:
            ignored += 1
            continue
        leader = inspector.stat(pgid)
        if leader is not None and leader.state not in _DEAD:
            same = leader.start_time == start_time and (
                record.get("exe") is None or inspector.exe(pgid) == record.get("exe")
            )
            if not same:
                ignored += 1  # PGID reused by an unrelated process: never touch it
                continue
        members = inspector.group_members(pgid)
        if leader is None or leader.state in _DEAD:
            members = [m for m in members if m.sid == pgid and m.start_time >= start_time]
        if members:
            try:
                kill_group(pgid, signal.SIGKILL)
                killed += 1
            except ProcessLookupError:
                pass
    log_event(
        logger,
        logging.INFO,
        "worker_recovery_sweep",
        records=records,
        groups_killed=killed,
        ignored=ignored,
    )
    return records, killed, ignored
