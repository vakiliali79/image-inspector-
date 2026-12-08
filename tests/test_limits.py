"""Admission control: rate limit, single active job, bounded queue."""

import pytest

from image_inspector.bot.limits import AdmissionControl
from image_inspector.errors import ErrorCode


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_single_active_job_per_user() -> None:
    ac = AdmissionControl(workers=1, queue_max=5, per_minute=10, clock=Clock())
    assert ac.try_admit("a").admitted
    busy = ac.try_admit("a")
    assert not busy.admitted
    assert busy.error_code is ErrorCode.USER_BUSY
    ac.release("a")
    assert ac.try_admit("a").admitted


def test_rate_limit_sliding_window() -> None:
    clock = Clock()
    ac = AdmissionControl(workers=4, queue_max=4, per_minute=3, clock=clock)
    for _ in range(3):
        assert ac.try_admit("a").admitted
        ac.release("a")
        clock.now += 1
    limited = ac.try_admit("a")
    assert limited.error_code is ErrorCode.RATE_LIMITED
    assert ac.try_admit("b").admitted  # other users unaffected
    clock.now += 58  # first request is now 60 s old
    assert ac.try_admit("a").admitted


def test_rejected_requests_do_not_consume_rate() -> None:
    clock = Clock()
    ac = AdmissionControl(workers=1, queue_max=0, per_minute=2, clock=clock)
    assert ac.try_admit("a").admitted
    for _ in range(5):
        assert ac.try_admit("a").error_code is ErrorCode.USER_BUSY
    ac.release("a")
    assert ac.try_admit("a").admitted


def test_bounded_queue_and_positions() -> None:
    ac = AdmissionControl(workers=2, queue_max=2, per_minute=10, clock=Clock())
    positions = [ac.try_admit(u).position for u in "abcd"]
    assert positions == [0, 0, 1, 2]
    full = ac.try_admit("e")
    assert not full.admitted
    assert full.error_code is ErrorCode.QUEUE_FULL
    ac.release("a")
    assert ac.try_admit("e").admitted


def test_closed_rejects_everything() -> None:
    ac = AdmissionControl(workers=1, queue_max=1, per_minute=10, clock=Clock())
    ac.close()
    assert ac.try_admit("a").error_code is ErrorCode.SHUTTING_DOWN


def test_history_memory_is_bounded() -> None:
    clock = Clock()
    ac = AdmissionControl(workers=1, queue_max=0, per_minute=5, clock=clock)
    for i in range(10_000):
        assert ac.try_admit(f"u{i}").admitted
        ac.release(f"u{i}")
    clock.now += 61
    assert ac.try_admit("late").admitted
    assert len(ac._history) == 1


@pytest.mark.parametrize(("w", "q", "r"), [(0, 1, 1), (1, -1, 1), (1, 1, 0)])
def test_invalid_limits(w: int, q: int, r: int) -> None:
    with pytest.raises(ValueError, match=r"invalid|refusing"):
        AdmissionControl(workers=w, queue_max=q, per_minute=r)
