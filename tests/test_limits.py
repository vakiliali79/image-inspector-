"""Admission control: rate limit, single active job, bounded queue."""

import pytest

from image_inspector.bot.limits import MAX_TRACKED_USERS, AdmissionControl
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
    for i in range(MAX_TRACKED_USERS):
        assert ac.try_admit(f"u{i}").admitted
        ac.release(f"u{i}")
    assert ac.tracked_users == MAX_TRACKED_USERS
    clock.now += 61
    assert ac.try_admit("late").admitted
    assert ac.tracked_users == 1
    assert ac.tracked_entries == 1


def test_hard_cap_rejects_new_users_while_entries_are_active() -> None:
    clock = Clock()
    ac = AdmissionControl(workers=1, queue_max=0, per_minute=3, clock=clock, max_tracked_users=3)
    for user in ("a", "b", "c"):
        assert ac.try_admit(user).admitted
        ac.release(user)
        clock.now += 1
    # Every tracked entry is still inside the window: a new user is refused (fail closed).
    for i in range(1_000):
        refused = ac.try_admit(f"new{i}")
        assert not refused.admitted
        assert refused.error_code is ErrorCode.QUEUE_FULL
    assert ac.tracked_users == 3  # no growth, however many new users arrive
    assert ac.tracked_entries == 3
    # Already tracked users keep their normal per-user limit.
    assert ac.try_admit("a").admitted
    ac.release("a")
    # Capacity frees up as entries expire: at t=1061, "a"(1000) and "b"(1001) have expired,
    # "c"(1002) and "a"(1003) are still live.
    clock.now = 1000.0 + 60.0 + 1.0
    assert ac.tracked_users == 3  # expiry runs lazily on the next call
    assert ac.try_admit("new").admitted
    assert ac.tracked_users == 3  # "b" dropped, "new" added
    ac.release("new")


def test_cap_counts_users_not_entries() -> None:
    clock = Clock()
    ac = AdmissionControl(workers=1, queue_max=0, per_minute=5, clock=clock, max_tracked_users=2)
    for _ in range(5):
        assert ac.try_admit("a").admitted
        ac.release("a")
    assert ac.try_admit("b").admitted
    ac.release("b")
    assert ac.tracked_entries == 6
    assert ac.try_admit("c").error_code is ErrorCode.QUEUE_FULL
    assert ac.try_admit("a").error_code is ErrorCode.RATE_LIMITED  # own limit still applies


def test_rate_limit_still_enforced_at_cap() -> None:
    clock = Clock()
    ac = AdmissionControl(workers=1, queue_max=0, per_minute=1, clock=clock, max_tracked_users=1)
    assert ac.try_admit("a").admitted
    ac.release("a")
    assert ac.try_admit("a").error_code is ErrorCode.RATE_LIMITED
    assert ac.try_admit("b").error_code is ErrorCode.QUEUE_FULL
    clock.now += 60
    assert ac.try_admit("b").admitted  # "a" expired, freeing the slot
    assert ac.tracked_users == 1


def test_memory_stays_bounded_under_many_distinct_users() -> None:
    clock = Clock()
    ac = AdmissionControl(workers=4, queue_max=4, per_minute=5, clock=clock, max_tracked_users=100)
    peak_users = peak_entries = 0
    for i in range(20_000):  # 20,000 distinct users, 0.01 s apart (200 per window)
        clock.now += 0.01
        if ac.try_admit(f"u{i}").admitted:
            ac.release(f"u{i}")
        peak_users = max(peak_users, ac.tracked_users)
        peak_entries = max(peak_entries, ac.tracked_entries)
    assert peak_users == 100
    assert peak_entries <= 100 * 5


@pytest.mark.parametrize(
    ("w", "q", "r", "m"), [(0, 1, 1, 1), (1, -1, 1, 1), (1, 1, 0, 1), (1, 1, 1, 0)]
)
def test_invalid_limits(w: int, q: int, r: int, m: int) -> None:
    with pytest.raises(ValueError, match=r"invalid|refusing"):
        AdmissionControl(workers=w, queue_max=q, per_minute=r, max_tracked_users=m)
