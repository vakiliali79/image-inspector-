"""The daily epoch schedule (Plan §7.3, §8.5). One definition, used by every process.

Epoch *e* starts at ``S_e = e * DAY + R`` (``R``: the daily roll time, seconds after
00:00 UTC). Its master-key version is created with destruction fixed to start at
``S_e + 6 days`` and completed by the KMS within its maximum delay (≤ 24 h), so by
``S_e + 7 days``. Every process that ever held plaintext of epoch *e* keys must have
exited before ``S_e + 6 days`` (hard limit).
"""

import re
from typing import Final

DAY: Final[float] = 86_400.0
BACKUP_RETENTION: Final[float] = 6 * DAY
DESTROY_START: Final[float] = 6 * DAY
DESTROY_COMPLETE: Final[float] = 7 * DAY
POOL_SIZE: Final[int] = 5
LEDGER_RETENTION: Final[float] = 14 * DAY
TRASH_RETENTION: Final[float] = 30 * DAY
ROTATION_INTERVAL: Final[float] = 30 * DAY
_ROLL_TIME_RE: Final[re.Pattern[str]] = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")


def parse_roll_time(text: str) -> float:
    """``"HH:MM"`` (UTC) → seconds after midnight."""
    match = _ROLL_TIME_RE.fullmatch(text)
    if match is None:
        raise ValueError("roll time must be HH:MM (UTC)")
    return float(int(match.group(1)) * 3600 + int(match.group(2)) * 60)


def epoch_of(t: float, offset: float) -> int:
    """The epoch whose planned interval contains ``t``."""
    return int((t - offset) // DAY)


def start_of(epoch: int, offset: float) -> float:
    return epoch * DAY + offset


def destroy_at(epoch: int, offset: float) -> float:
    """Fixed destruction start of the epoch's master-key version (= backup expiry)."""
    return start_of(epoch, offset) + DESTROY_START


def hard_limit(epoch: int, offset: float) -> float:
    """No process may hold plaintext of this epoch's keys at or after this time."""
    return start_of(epoch, offset) + DESTROY_START


def destroyed_by(epoch: int, offset: float) -> float:
    return start_of(epoch, offset) + DESTROY_COMPLETE
