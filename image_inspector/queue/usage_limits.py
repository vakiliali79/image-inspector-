"""Per-user and global usage limits and cost ceilings (Plan §20; D13).

Checked at intake and again just before each provider request. The unit of the image
limits is a **request job**: a job whose provider stage starts (a reused duplicate result
costs nothing and does not count). Jobs in flight are counted through in-memory
reservations, so concurrent uploads cannot overshoot a limit.

Cost ceilings use a worst-case **reservation** per job (input estimate + ``max_tokens``
output at the highest price of the pricing version in force). It is settled with the
actual cost; when the usage stays unknown, the reservation remains counted for limits
(``cost_reserved_micro``) but is never displayed as a cost. If a ceiling is configured
and no pricing version exists, the request is refused (fail closed).

At 80 % of a per-user limit or ceiling the reply carries a Persian warning.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_CEILING, Decimal
from typing import Final, Literal

from image_inspector.errors import ErrorCode
from image_inspector.pricing import PricingVersion

WarningKind = Literal["daily", "monthly", "user_cost"]
WARN_RATIO: Final[float] = 0.8


@dataclass(frozen=True)
class LimitConfig:
    user_daily_images: int = 50
    user_monthly_images: int = 1000
    user_monthly_cost_micro: int | None = None
    global_daily_cost_micro: int | None = None
    global_monthly_cost_micro: int | None = None
    reservation_input_tokens: int = 8000
    max_output_tokens: int = 4096

    @property
    def needs_pricing(self) -> bool:
        return any(
            v is not None
            for v in (
                self.user_monthly_cost_micro,
                self.global_daily_cost_micro,
                self.global_monthly_cost_micro,
            )
        )


@dataclass(frozen=True)
class LimitDecision:
    allowed: bool
    code: ErrorCode | None = None
    warnings: tuple[WarningKind, ...] = ()
    remaining_today: int | None = None


# (user_key or None for global, first ISO day, last ISO day) -> (requests, cost for limits)
WindowReader = Callable[[str | None, str, str], Awaitable[tuple[int, int]]]


def worst_case_micro(version: PricingVersion | None, config: LimitConfig) -> int | None:
    """Reservation for one request: input estimate + max output at the highest prices."""
    if version is None:
        return None
    offpeak = (version.offpeak_input_hit, version.offpeak_input_miss, version.offpeak_output)
    p_in = max(version.input_hit, version.input_miss, *(p for p in offpeak[:2] if p is not None))
    p_out = max(version.output, offpeak[2] or 0)
    total = (
        Decimal(config.reservation_input_tokens) * p_in + Decimal(config.max_output_tokens) * p_out
    )
    return int((total / Decimal(1_000_000)).to_integral_value(rounding=ROUND_CEILING))


@dataclass
class _Reservation:
    user_key: str
    cost_micro: int


@dataclass
class UsageLimits:
    config: LimitConfig
    read_window: WindowReader
    reservations: dict[str, _Reservation] = field(default_factory=dict)

    def _reserved(self, user_key: str | None) -> tuple[int, int]:
        items = [r for r in self.reservations.values() if user_key in (None, r.user_key)]
        return len(items), sum(r.cost_micro for r in items)

    async def check(
        self,
        user_key: str,
        today: date,
        reservation_micro: int | None,
        *,
        job_id: str | None = None,
    ) -> LimitDecision:
        """Would one more request job for this user stay within every limit?

        ``job_id``: a job already holding a reservation (the re-check before a request)
        is not counted twice."""
        cfg = self.config
        own = self.reservations.get(job_id) if job_id else None
        day = today.isoformat()
        month_start = today.replace(day=1).isoformat()
        day_req, _ = await self.read_window(user_key, day, day)
        month_req, month_cost = await self.read_window(user_key, month_start, day)
        res_n, res_cost = self._reserved(user_key)
        if own is not None:
            res_n, res_cost = res_n - 1, res_cost - own.cost_micro
        extra_cost = reservation_micro or 0
        if cfg.needs_pricing and reservation_micro is None:
            return LimitDecision(False, ErrorCode.GLOBAL_COST_LIMIT)
        daily = day_req + res_n + 1
        monthly = month_req + res_n + 1
        if daily > cfg.user_daily_images:
            return LimitDecision(False, ErrorCode.DAILY_LIMIT)
        if monthly > cfg.user_monthly_images:
            return LimitDecision(False, ErrorCode.MONTHLY_LIMIT)
        user_cost = month_cost + res_cost + extra_cost
        if cfg.user_monthly_cost_micro is not None and user_cost > cfg.user_monthly_cost_micro:
            return LimitDecision(False, ErrorCode.USER_COST_LIMIT)
        if cfg.global_daily_cost_micro is not None or cfg.global_monthly_cost_micro is not None:
            _, g_cost = self._reserved(None)
            if own is not None:
                g_cost -= own.cost_micro
            _, g_day = await self.read_window(None, day, day)
            _, g_month = await self.read_window(None, month_start, day)
            if (
                cfg.global_daily_cost_micro is not None
                and g_day + g_cost + extra_cost > cfg.global_daily_cost_micro
            ) or (
                cfg.global_monthly_cost_micro is not None
                and g_month + g_cost + extra_cost > cfg.global_monthly_cost_micro
            ):
                return LimitDecision(False, ErrorCode.GLOBAL_COST_LIMIT)
        warnings: list[WarningKind] = []
        if daily >= WARN_RATIO * cfg.user_daily_images:
            warnings.append("daily")
        if monthly >= WARN_RATIO * cfg.user_monthly_images:
            warnings.append("monthly")
        if (
            cfg.user_monthly_cost_micro is not None
            and user_cost >= WARN_RATIO * cfg.user_monthly_cost_micro
        ):
            warnings.append("user_cost")
        return LimitDecision(True, None, tuple(warnings), cfg.user_daily_images - daily)

    def reserve(self, job_id: str, user_key: str, cost_micro: int | None) -> None:
        self.reservations[job_id] = _Reservation(user_key, cost_micro or 0)

    def reservation(self, job_id: str) -> int:
        r = self.reservations.get(job_id)
        return r.cost_micro if r else 0

    def settle(self, job_id: str) -> None:
        """Drop the in-memory reservation once the job's usage has been recorded."""
        self.reservations.pop(job_id, None)
