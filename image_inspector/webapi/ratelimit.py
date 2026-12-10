"""Fixed-window rate limits per key (user or IP), bounded in memory (Plan §11)."""

from collections import OrderedDict
from typing import Final

from image_inspector.clock import Clock

WINDOW: Final[float] = 60.0
MAX_KEYS: Final[int] = 50_000


class RateLimiter:
    def __init__(self, clock: Clock, per_minute: int, *, max_keys: int = MAX_KEYS) -> None:
        self._clock = clock
        self._limit = per_minute
        self._max = max_keys
        self._windows: OrderedDict[str, tuple[float, int]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._windows)

    def hit(self, key: str) -> float | None:
        """Count one request. None if allowed, else the seconds until the window resets."""
        now = self._clock.now()
        start, count = self._windows.get(key, (now, 0))
        if now - start >= WINDOW:
            start, count = now, 0
        if count >= self._limit:
            return max(1.0, WINDOW - (now - start))
        self._windows[key] = (start, count + 1)
        self._windows.move_to_end(key)
        while len(self._windows) > self._max:
            self._windows.popitem(last=False)
        return None
