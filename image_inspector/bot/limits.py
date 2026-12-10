"""Admission control: per-user rate limit, one active job per user, bounded queue.

Everything here is in memory and keyed by the pseudonymous ``user_key``; nothing is
persisted (state resets on restart). Capacity = ``worker_count`` running +
``queue_max_size`` waiting. Waiting jobs are served in arrival order by the supervisor
(FIFO waiters).

Memory bound (hard cap)
-----------------------
The rate-limit history tracks at most ``max_tracked_users`` distinct users (default
:data:`MAX_TRACKED_USERS`), each with at most ``per_minute`` timestamps, so it holds at
most ``max_tracked_users * per_minute`` entries. Expired entries are dropped on every call,
in amortised O(1), using one global arrival-ordered queue.

When the cap is reached and every tracked user still has an entry inside the window, a
request from a **new** (untracked) user is rejected with ``E_QUEUE_FULL`` ("server busy,
try later"). This fails closed: admitting an untracked user would bypass the per-user
rate limit. Users already tracked are unaffected. Capacity frees up within
``WINDOW_SECONDS`` at the latest, as entries expire.

The clock must be monotonic (``time.monotonic`` by default).
"""

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from image_inspector.errors import ErrorCode

WINDOW_SECONDS: Final[float] = 60.0
MAX_TRACKED_USERS: Final[int] = 10_000


@dataclass(frozen=True, slots=True)
class Admission:
    admitted: bool
    error_code: ErrorCode | None = None
    position: int = 0  # 0 = runs immediately; n > 0 = n-th in the waiting queue


class AdmissionControl:
    def __init__(
        self,
        *,
        workers: int,
        queue_max: int,
        per_minute: int,
        clock: Callable[[], float] = time.monotonic,
        max_tracked_users: int = MAX_TRACKED_USERS,
    ) -> None:
        if workers < 1 or queue_max < 0 or per_minute < 1 or max_tracked_users < 1:
            raise ValueError("invalid admission limits")
        self._workers = workers
        self._capacity = workers + queue_max
        self._per_minute = per_minute
        self._max_users = max_tracked_users
        self._clock = clock
        self._active: set[str] = set()
        # Per-user admission times, and the same entries in global arrival order.
        self._history: dict[str, deque[float]] = {}
        self._arrivals: deque[tuple[float, str]] = deque()
        self._open = True

    @property
    def in_flight(self) -> int:
        return len(self._active)

    @property
    def tracked_users(self) -> int:
        return len(self._history)

    @property
    def tracked_entries(self) -> int:
        return len(self._arrivals)

    def close(self) -> None:
        """Stop admitting new jobs (shutdown)."""
        self._open = False

    def _expire(self, now: float) -> None:
        """Drop every entry older than the window. Amortised O(1) per admitted entry."""
        cutoff = now - WINDOW_SECONDS
        arrivals = self._arrivals
        while arrivals and arrivals[0][0] <= cutoff:
            _, key = arrivals.popleft()
            history = self._history.get(key)
            if history:
                history.popleft()  # entries of one user expire in the same order
                if not history:
                    del self._history[key]

    def try_admit(self, user_key: str) -> Admission:
        if not self._open:
            return Admission(False, ErrorCode.SHUTTING_DOWN)
        if user_key in self._active:
            return Admission(False, ErrorCode.USER_BUSY)
        now = self._clock()
        self._expire(now)
        history = self._history.get(user_key)
        if history is not None and len(history) >= self._per_minute:
            return Admission(False, ErrorCode.RATE_LIMITED)
        if len(self._active) >= self._capacity:
            return Admission(False, ErrorCode.QUEUE_FULL)
        if history is None and len(self._history) >= self._max_users:
            return Admission(False, ErrorCode.QUEUE_FULL)  # hard cap: fail closed
        if history is None:
            history = self._history[user_key] = deque()
        history.append(now)
        self._arrivals.append((now, user_key))
        self._active.add(user_key)
        position = max(0, len(self._active) - self._workers)
        return Admission(True, position=position)

    def check_rate(self, user_key: str) -> ErrorCode | None:
        """Per-user requests per minute only (P8: capacity and per-user concurrency are
        the fair scheduler's job, ``queue/scheduler.py``). Records the request when
        allowed; returns the refusal code otherwise. Same memory cap as ``try_admit``."""
        if not self._open:
            return ErrorCode.SHUTTING_DOWN
        now = self._clock()
        self._expire(now)
        history = self._history.get(user_key)
        if history is not None and len(history) >= self._per_minute:
            return ErrorCode.RATE_LIMITED
        if history is None and len(self._history) >= self._max_users:
            return ErrorCode.QUEUE_FULL  # hard cap: fail closed
        if history is None:
            history = self._history[user_key] = deque()
        history.append(now)
        self._arrivals.append((now, user_key))
        return None

    def release(self, user_key: str) -> None:
        self._active.discard(user_key)
