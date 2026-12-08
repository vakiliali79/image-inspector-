"""Admission control: per-user rate limit, one active job per user, bounded queue.

Everything here is in memory and keyed by the pseudonymous ``user_key``; nothing is
persisted. Capacity = ``worker_count`` running + ``queue_max_size`` waiting. Waiting
jobs are served in arrival order by the supervisor (FIFO waiters).
"""

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from image_inspector.errors import ErrorCode

WINDOW_SECONDS: Final[float] = 60.0
_MAX_TRACKED_USERS: Final[int] = 10_000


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
    ) -> None:
        if workers < 1 or queue_max < 0 or per_minute < 1:
            raise ValueError("invalid admission limits")
        self._workers = workers
        self._capacity = workers + queue_max
        self._per_minute = per_minute
        self._clock = clock
        self._active: set[str] = set()
        self._history: dict[str, deque[float]] = {}
        self._open = True

    @property
    def in_flight(self) -> int:
        return len(self._active)

    def close(self) -> None:
        """Stop admitting new jobs (shutdown)."""
        self._open = False

    def _prune(self, now: float) -> None:
        cutoff = now - WINDOW_SECONDS
        for key in list(self._history):
            history = self._history[key]
            while history and history[0] <= cutoff:
                history.popleft()
            if not history:
                del self._history[key]

    def try_admit(self, user_key: str) -> Admission:
        if not self._open:
            return Admission(False, ErrorCode.SHUTTING_DOWN)
        if user_key in self._active:
            return Admission(False, ErrorCode.USER_BUSY)
        now = self._clock()
        history = self._history.get(user_key)
        if history is not None:
            while history and history[0] <= now - WINDOW_SECONDS:
                history.popleft()
        if history is not None and len(history) >= self._per_minute:
            return Admission(False, ErrorCode.RATE_LIMITED)
        if len(self._active) >= self._capacity:
            return Admission(False, ErrorCode.QUEUE_FULL)
        if len(self._history) >= _MAX_TRACKED_USERS:
            self._prune(now)
        self._history.setdefault(user_key, deque()).append(now)
        self._active.add(user_key)
        position = max(0, len(self._active) - self._workers)
        return Admission(True, position=position)

    def release(self, user_key: str) -> None:
        self._active.discard(user_key)
