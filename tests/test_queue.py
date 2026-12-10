"""P8: fair scheduler, retry policy, circuit breaker, pacer, usage limits, idempotency keys."""

import asyncio
import random
from datetime import date

import pytest

from image_inspector.errors import ErrorCode
from image_inspector.queue.idempotency import KeyedHashes, SeenSources
from image_inspector.queue.resilience import (
    MAX_RETRY_AFTER_SECONDS,
    CircuitBreaker,
    RequestPacer,
    RetryPolicy,
    parse_retry_after,
)
from image_inspector.queue.scheduler import (
    AdmissionRefused,
    FairScheduler,
    Ticket,
    TicketCancelled,
)
from image_inspector.queue.usage_limits import LimitConfig, UsageLimits

KEY = b"k" * 32

# ------------------------------------------------------------------ scheduler


async def _run_all(sched: FairScheduler, tickets: list[Ticket], order: list[str]) -> None:
    async def one(t: Ticket) -> None:
        await sched.acquire(t)
        order.append(t.user_key)
        await asyncio.sleep(0)
        sched.finish(t)

    await asyncio.gather(*(one(t) for t in tickets))


@pytest.mark.asyncio
async def test_fairness_heavy_user_does_not_starve_another() -> None:
    """User A queues 100 jobs, then user B queues 1: B is served within the next
    round-robin turn, not after A's backlog (Plan §19.2)."""
    sched = FairScheduler(global_capacity=200, user_capacity=200, provider_concurrency=1)
    a = [sched.admit("a") for _ in range(100)]
    b = sched.admit("b")
    order: list[str] = []
    await _run_all(sched, [*a, b], order)
    assert len(order) == 101
    assert order.index("b") <= 2


@pytest.mark.asyncio
async def test_round_robin_three_users() -> None:
    sched = FairScheduler(global_capacity=30, user_capacity=10, provider_concurrency=1)
    tickets = [sched.admit(u) for u in ("a",) * 5 + ("b",) * 5 + ("c",) * 5]
    order: list[str] = []
    await _run_all(sched, tickets, order)
    # after the first grant, every window of three contains each user once
    for i in range(1, 13, 3):
        assert sorted(order[i : i + 3]) == ["a", "b", "c"] or i + 3 > len(order)


@pytest.mark.asyncio
async def test_per_user_concurrency_one() -> None:
    sched = FairScheduler(provider_concurrency=4, user_concurrency=1)
    t1, t2 = sched.admit("a"), sched.admit("a")
    await sched.acquire(t1)
    waiter = asyncio.ensure_future(sched.acquire(t2))
    await asyncio.sleep(0)
    assert not waiter.done()  # a second slot is free, but not for the same user
    assert sched.position(t2) == 1
    sched.finish(t1)
    await asyncio.wait_for(waiter, 1)
    sched.finish(t2)
    assert sched.unfinished() == 0


def test_capacity_limits_and_shutdown() -> None:
    sched = FairScheduler(global_capacity=3, user_capacity=2)
    sched.admit("a")
    sched.admit("a")
    with pytest.raises(AdmissionRefused) as exc:
        sched.admit("a")
    assert exc.value.code is ErrorCode.USER_QUEUE_FULL
    sched.admit("b")
    with pytest.raises(AdmissionRefused) as exc:
        sched.admit("c")
    assert exc.value.code is ErrorCode.QUEUE_FULL
    sched.close()
    with pytest.raises(AdmissionRefused) as exc:
        sched.admit("d")
    assert exc.value.code is ErrorCode.SHUTTING_DOWN


def test_invalid_limits_refused() -> None:
    with pytest.raises(ValueError, match="positive"):
        FairScheduler(provider_concurrency=0)


@pytest.mark.asyncio
async def test_cancel_queued_makes_no_request() -> None:
    sched = FairScheduler(provider_concurrency=1)
    running, queued = sched.admit("a"), sched.admit("b")
    await sched.acquire(running)
    waiter = asyncio.ensure_future(sched.acquire(queued))
    await asyncio.sleep(0)
    assert sched.cancel(queued.job_id, "b") == "queued"
    with pytest.raises(TicketCancelled):
        await waiter
    sched.finish(queued)
    assert sched.cancel(running.job_id, "a") == "in_flight"
    assert running.cancel_requested
    assert sched.cancel(running.job_id, "b") == "unknown"  # another user's job
    assert sched.cancel("0" * 32, "a") == "unknown"
    sched.finish(running)
    assert sched.metrics().running == 0


@pytest.mark.asyncio
async def test_cancel_before_acquire() -> None:
    sched = FairScheduler()
    t = sched.admit("a")
    assert sched.cancel(t.job_id, "a") == "queued"
    with pytest.raises(TicketCancelled):
        await sched.acquire(t)
    sched.finish(t)
    assert sched.unfinished() == 0


@pytest.mark.asyncio
async def test_task_cancellation_withdraws_ticket() -> None:
    sched = FairScheduler(provider_concurrency=1)
    a, b = sched.admit("a"), sched.admit("b")
    await sched.acquire(a)
    waiter = asyncio.ensure_future(sched.acquire(b))
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert sched.metrics().waiting == 0
    sched.finish(a)
    sched.finish(b)
    assert sched.metrics().running == 0


@pytest.mark.asyncio
async def test_load_1000_jobs_bounded() -> None:
    """Load with a fake provider: every job completes, concurrency never exceeds the
    provider limit and no internal structure grows unbounded."""
    sched = FairScheduler(global_capacity=1000, user_capacity=100, provider_concurrency=2)
    tickets = [sched.admit(f"u{i % 10}") for i in range(1000)]
    peak = 0

    async def one(t: Ticket) -> None:
        nonlocal peak
        await sched.acquire(t)
        peak = max(peak, sched.metrics().running)
        await asyncio.sleep(0)
        sched.finish(t)

    await asyncio.gather(*(one(t) for t in tickets))
    assert peak <= 2
    assert sched.unfinished() == 0
    assert sched.metrics().waiting == 0
    assert sched._tickets == {}
    assert not sched._rotation


# ------------------------------------------------------------------ resilience


def test_retry_after_parsing() -> None:
    assert parse_retry_after("7") == 7.0
    assert parse_retry_after("99999") == MAX_RETRY_AFTER_SECONDS
    assert parse_retry_after(None) is None
    assert parse_retry_after("soon") is None
    when = "Wed, 21 Oct 2015 07:28:10 GMT"
    assert parse_retry_after(when, now=1445412480.0) == 10.0


def test_retry_delay_jittered_and_capped() -> None:
    policy = RetryPolicy(base_delay=1.0, max_delay=4.0)
    rng = random.Random(1)  # noqa: S311 - deterministic jitter in a test
    for n in range(1, 8):
        d = policy.delay(n, rng)
        cap = min(4.0, 2 ** (n - 1))
        assert cap / 2 <= d <= cap


def test_circuit_breaker_opens_and_recovers() -> None:
    now = [1000.0]
    changes: list[str] = []
    breaker = CircuitBreaker(threshold=2, cooldown=60, clock=lambda: now[0])
    breaker.on_change = lambda b: changes.append(b.state)
    breaker.record_failure()
    states = [breaker.state]
    breaker.record_failure(retry_after=120)
    states.append(breaker.state)
    assert states == ["closed", "open"]
    assert breaker.remaining() == 120
    now[0] += 121
    assert breaker.state in ("closed", "half_open")
    breaker.record_success()
    assert breaker.state == "closed"
    snap = breaker.snapshot()
    other = CircuitBreaker(clock=lambda: now[0])
    other.load(snap)
    assert other.failures == 0
    assert changes


@pytest.mark.asyncio
async def test_pacer_waits_instead_of_refusing() -> None:
    now = [0.0]
    slept: list[float] = []

    async def fake_sleep(s: float) -> None:
        slept.append(s)
        now[0] += s

    pacer = RequestPacer(per_minute=2, clock=lambda: now[0], sleep=fake_sleep)
    for _ in range(3):
        await pacer.wait_turn()
    assert slept
    assert slept[0] == pytest.approx(60.0)


# ------------------------------------------------------------------ usage limits


class Window:
    """Fake usage table: per (user or None, ISO day) -> (requests, cost)."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str | None, str], tuple[int, int]] = {}

    def add(self, user: str, day: str, requests: int, cost: int = 0) -> None:
        for key in ((user, day), (None, day)):
            r, c = self.rows.get(key, (0, 0))
            self.rows[key] = (r + requests, c + cost)

    async def read(self, user: str | None, first: str, last: str) -> tuple[int, int]:
        r = c = 0
        for (u, d), (rr, cc) in self.rows.items():
            if u == user and first <= d <= last:
                r, c = r + rr, c + cc
        return r, c


TODAY = date(2026, 12, 10)


@pytest.mark.asyncio
async def test_daily_limit_with_reservations() -> None:
    w = Window()
    limits = UsageLimits(LimitConfig(user_daily_images=3, user_monthly_images=10), w.read)
    w.add("u", TODAY.isoformat(), 1)
    ok = await limits.check("u", TODAY, None)
    assert ok.allowed
    assert ok.remaining_today == 1
    limits.reserve("j1", "u", None)
    second = await limits.check("u", TODAY, None)
    assert second.allowed
    assert "daily" in second.warnings  # 3 of 3 >= 80 %
    limits.reserve("j2", "u", None)
    refused = await limits.check("u", TODAY, None)
    assert refused.code is ErrorCode.DAILY_LIMIT
    # the re-check of a job holding a reservation does not count it twice
    assert (await limits.check("u", TODAY, None, job_id="j2")).allowed
    limits.settle("j1")
    limits.settle("j2")
    assert (await limits.check("other", TODAY, None)).allowed  # per user


@pytest.mark.asyncio
async def test_monthly_limit_and_new_day() -> None:
    w = Window()
    limits = UsageLimits(LimitConfig(user_daily_images=5, user_monthly_images=6), w.read)
    w.add("u", "2026-12-01", 3)
    w.add("u", "2026-12-09", 3)
    assert (await limits.check("u", TODAY, None)).code is ErrorCode.MONTHLY_LIMIT
    assert (await limits.check("u", date(2027, 1, 1), None)).allowed  # new month
    w.add("u", "2026-11-30", 5)  # last month does not count
    assert (await limits.check("u", TODAY, None)).code is ErrorCode.MONTHLY_LIMIT


@pytest.mark.asyncio
async def test_cost_ceilings_and_fail_closed() -> None:
    w = Window()
    cfg = LimitConfig(user_monthly_cost_micro=1000, global_daily_cost_micro=1500)
    limits = UsageLimits(cfg, w.read)
    assert (await limits.check("u", TODAY, None)).code is ErrorCode.GLOBAL_COST_LIMIT
    w.add("u", TODAY.isoformat(), 1, cost=700)
    d = await limits.check("u", TODAY, 200)
    assert d.allowed
    assert "user_cost" in d.warnings
    assert (await limits.check("u", TODAY, 400)).code is ErrorCode.USER_COST_LIMIT
    w.add("v", TODAY.isoformat(), 1, cost=700)
    assert (await limits.check("x", TODAY, 200)).code is ErrorCode.GLOBAL_COST_LIMIT
    assert limits.reservation("missing") == 0


# ------------------------------------------------------------------ idempotency


def test_keyed_hashes_are_keyed_and_per_user() -> None:
    h = KeyedHashes(KEY)
    assert h.source(1, 2) == h.source(1, 2)
    assert h.source(1, 2) != h.source(1, 3)
    assert h.source(1, 2) != KeyedHashes(b"z" * 32).source(1, 2)
    assert h.content("a", b"img") != h.content("b", b"img")  # not linkable across users
    assert len(h.content("a", b"img")) == 64
    with pytest.raises(ValueError, match="short"):
        KeyedHashes(b"short")


def test_seen_sources_bounded() -> None:
    seen = SeenSources(limit=3)
    assert seen.claim("a")
    assert not seen.claim("a")
    for k in "bcd":
        assert seen.claim(k)
    assert seen.claim("a")  # evicted, bounded memory
    seen.forget("a")
    assert seen.claim("a")
