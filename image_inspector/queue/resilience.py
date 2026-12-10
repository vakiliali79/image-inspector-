"""Retry policy, circuit breaker and global request pacing (Plan §19.3, §20).

Retry classes (decided by :func:`retry_class`):

* ``before_send`` — the connection failed before the request was sent: retried;
* ``rate_limited`` — HTTP 429: retried, honouring ``Retry-After``; repeated 429s open the
  circuit breaker (a global cool-down for every provider request);
* ``server`` — HTTP 500/502/503 or a 200 answer reporting ``aborted`` or
  ``insufficient_system_resource``: retried with backoff; counts toward the breaker;
* ``uncertain`` — a read timeout or a broken connection **after** the request was sent
  (the provider may have processed and billed it), and 504: **never retried**;
* ``permanent`` — 400, 401, 402, 403, 413, 422, refusals, content filter, bad answers:
  never retried.

Every attempt is reported to the caller so it can be recorded as its own usage row.
"""

import asyncio
import random
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Final, Literal

RetryClass = Literal["before_send", "rate_limited", "server", "uncertain", "permanent"]
RETRYABLE: Final[frozenset[str]] = frozenset({"before_send", "rate_limited", "server"})
MAX_RETRY_AFTER_SECONDS: Final[float] = 300.0


def parse_retry_after(value: str | None, now: float | None = None) -> float | None:
    """Seconds to wait from a ``Retry-After`` header (delta-seconds or HTTP date)."""
    if not value:
        return None
    text = value.strip()
    if text.isdigit():
        return min(float(int(text)), MAX_RETRY_AFTER_SECONDS)
    try:
        moment = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    current = time.time() if now is None else now
    return max(0.0, min(moment.timestamp() - current, MAX_RETRY_AFTER_SECONDS))


@dataclass(frozen=True)
class RetryPolicy:
    max_retries: int = 3
    base_delay: float = 1.0
    max_delay: float = 30.0
    deadline_seconds: float = 300.0

    def delay(self, retry_number: int, rng: random.Random | None = None) -> float:
        """Exponential backoff with full jitter for the n-th retry (1-based)."""
        cap = min(self.max_delay, self.base_delay * (2 ** (retry_number - 1)))
        return (rng or random).uniform(cap / 2, cap)  # jitter, not security


BreakerState = Literal["closed", "open", "half_open"]


@dataclass
class CircuitBreaker:
    """Opens after ``threshold`` consecutive 429/5xx failures; every provider request then
    waits until ``cooldown`` has passed (jobs queue, nothing is dropped). One success
    closes it. The state is persisted in ``queue_state`` so a restart keeps the pause."""

    threshold: int = 5
    cooldown: float = 60.0
    clock: Callable[[], float] = time.time
    failures: int = 0
    open_until: float = 0.0
    on_change: Callable[["CircuitBreaker"], None] | None = None

    @property
    def state(self) -> BreakerState:
        if self.open_until > self.clock():
            return "open"
        return "half_open" if self.failures >= self.threshold else "closed"

    def remaining(self) -> float:
        return max(0.0, self.open_until - self.clock())

    def record_success(self) -> None:
        changed = self.failures != 0 or self.open_until != 0.0
        self.failures = 0
        self.open_until = 0.0
        if changed and self.on_change:
            self.on_change(self)

    def record_failure(self, retry_after: float | None = None) -> None:
        self.failures += 1
        if self.failures >= self.threshold:
            pause = max(self.cooldown, retry_after or 0.0)
            self.open_until = max(self.open_until, self.clock() + pause)
        if self.on_change:
            self.on_change(self)

    def snapshot(self) -> dict[str, float]:
        return {"failures": float(self.failures), "open_until": self.open_until}

    def load(self, data: dict[str, float]) -> None:
        self.failures = int(data.get("failures", 0))
        self.open_until = float(data.get("open_until", 0.0))


@dataclass
class RequestPacer:
    """Global provider requests per minute: excess requests **wait** (Plan §20)."""

    per_minute: int = 30
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    _sent: deque[float] = field(default_factory=deque)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def wait_turn(self) -> None:
        async with self._lock:
            while True:
                now = self.clock()
                while self._sent and self._sent[0] <= now - 60.0:
                    self._sent.popleft()
                if len(self._sent) < self.per_minute:
                    self._sent.append(now)
                    return
                await self.sleep(max(0.01, self._sent[0] + 60.0 - now))
