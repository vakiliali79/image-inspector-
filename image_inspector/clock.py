"""Wall-clock time for key schedules, destruction deadlines and watchdogs.

Production and development use :class:`SystemClock`. The test profile may use
:class:`FileClock`, which reads a Unix time (float seconds) from a file, so that several
real processes (KMS emulator, key holder, bot-side storage) share one simulated clock
(Plan §8.7: "real processes, the emulator and a fake clock"). Anything outside the test
profile refuses a file clock (:func:`clock_from_env`).
"""

import os
import time
from pathlib import Path
from typing import Final, Protocol

from image_inspector.errors import ConfigError

TEST_CLOCK_ENV: Final[str] = "II_TEST_CLOCK_FILE"


class Clock(Protocol):
    def now(self) -> float:
        """Unix time in seconds."""
        ...


class SystemClock:
    def now(self) -> float:
        return time.time()


class FileClock:
    """Simulated time read from a file on every call (test profile only)."""

    def __init__(self, path: Path) -> None:
        self._path = path

    @property
    def path(self) -> Path:
        return self._path

    def now(self) -> float:
        try:
            return float(self._path.read_text(encoding="ascii").strip())
        except (OSError, ValueError):
            # A test clock that cannot be read must not silently fall back to real time.
            raise ConfigError("test clock unreadable") from None

    def set(self, value: float) -> None:
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(repr(float(value)), encoding="ascii")
        os.replace(tmp, self._path)

    def advance(self, seconds: float) -> float:
        value = self.now() + seconds
        self.set(value)
        return value


def clock_from_env(app_env: str) -> Clock:
    """The clock for this process. ``II_TEST_CLOCK_FILE`` is honoured in the test
    profile only; in any other profile its presence is a configuration error."""
    path = os.environ.get(TEST_CLOCK_ENV)
    if not path:
        return SystemClock()
    if app_env != "test":
        raise ConfigError(f"{TEST_CLOCK_ENV} is allowed only when APP_ENV=test")
    return FileClock(Path(path))
