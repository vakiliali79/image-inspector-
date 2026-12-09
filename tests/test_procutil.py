"""/proc parsing and safe group signalling (workers/procutil.py)."""

import os
import signal
import sys

import pytest

from image_inspector.workers.procutil import kill_group, own_start_time, parse_stat, read_stat

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="needs Linux /proc")


def _stat_line(comm: str) -> str:
    fields = ["S", "1", "200", "200"] + ["0"] * 15 + ["123456"] + ["0"] * 30
    return f"4242 ({comm}) " + " ".join(fields)


@pytest.mark.parametrize("comm", ["python", "a b", "evil) Z 1 1 1", "))", "(x)"])
def test_parse_stat_with_hostile_command_names(comm: str) -> None:
    st = parse_stat(_stat_line(comm))
    assert (st.pid, st.state, st.ppid, st.pgid, st.sid, st.start_time) == (
        4242,
        "S",
        1,
        200,
        200,
        123456,
    )


def test_read_own_stat() -> None:
    st = read_stat(os.getpid())
    assert st is not None
    assert st.pid == os.getpid()
    assert st.pgid == os.getpgid(0)
    assert st.start_time == own_start_time()


def test_read_stat_of_missing_pid() -> None:
    assert read_stat(2**22 + 12345) is None


@pytest.mark.parametrize("pgid", [0, 1, -5])
def test_kill_group_refuses_invalid_groups(pgid: int) -> None:
    with pytest.raises(ValueError, match=r"invalid|refusing"):
        kill_group(pgid, signal.SIGKILL)


def test_kill_group_refuses_own_group() -> None:
    with pytest.raises(ValueError, match=r"invalid|refusing"):
        kill_group(os.getpgid(0), signal.SIGKILL)
