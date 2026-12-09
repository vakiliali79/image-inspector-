"""Async bridge between the bot and the secure store (P7).

Every call runs on the database thread that owns the SQLite connection
(:meth:`AsyncDatabase.run`). Key-holder unavailability becomes
:class:`~image_inspector.storage.keys.KeysUnavailableError`, which the bot shows as the
Persian maintenance message (no new images, no stored content served; Plan §7.2, §8.9).
"""

import sqlite3
from dataclasses import dataclass
from typing import Final

from image_inspector import pricing
from image_inspector.storage.db import AsyncDatabase
from image_inspector.storage.secure import SecureStorage, TickReport
from image_inspector.storage.vault import ImageInfo, UsageAttempt
from image_inspector.vision.client import AttemptUsage
from image_inspector.workers.protocol import MAX_THUMB_BYTES

PASS_EXTRACTION: Final[str] = "extraction"  # noqa: S105 - a pass name, not a secret
PROMPT_VERSION: Final[str] = "pass1-v1"


@dataclass(frozen=True)
class PricedAttempt:
    usage: AttemptUsage
    cost_micro: int | None


@dataclass(frozen=True)
class UsageTotals:
    input_tokens: int
    output_tokens: int
    cost_micro: int
    cost_unknown: int


def totals(attempts: list[PricedAttempt]) -> UsageTotals:
    """Sums over requests whose usage was reported; unknown ones are counted apart."""
    known = [a for a in attempts if a.usage.usage_available]
    return UsageTotals(
        input_tokens=sum(a.usage.prompt_tokens or 0 for a in known),
        output_tokens=sum(a.usage.completion_tokens or 0 for a in known),
        cost_micro=sum(a.cost_micro or 0 for a in attempts),
        cost_unknown=sum(1 for a in attempts if a.cost_micro is None),
    )


def price_only(
    conn: sqlite3.Connection, model: str, now: float, attempts: tuple[AttemptUsage, ...]
) -> list[PricedAttempt]:
    """Price attempts for the usage line when storage is off (nothing is stored)."""
    version = pricing.select(conn, model, now)
    return [
        PricedAttempt(
            a,
            pricing.estimate_micro(
                version, at=now, prompt_tokens=a.prompt_tokens,
                completion_tokens=a.completion_tokens, cache_hit_tokens=a.cache_hit_tokens,
                cache_miss_tokens=a.cache_miss_tokens,
            ),
        )
        for a in attempts
    ]  # fmt: skip


class StorageBridge:
    def __init__(self, db: AsyncDatabase, storage: SecureStorage, *, model: str) -> None:
        self._db = db
        self._storage = storage
        self._model = model

    @property
    def storage(self) -> SecureStorage:
        return self._storage

    @property
    def quota_bytes(self) -> int:
        return self._storage.quota_bytes

    async def available(self) -> bool:
        return await self._db.run(lambda: self._storage.started and self._storage.keys.available())

    async def check_quota(self, user_key: str, file_size: int) -> None:
        """Raises QuotaExceededError before download (no request, no cost). The estimate
        covers the original and a derivative of similar size; the exact check runs when
        the image is stored, still before any request."""
        estimate = 2 * max(0, file_size) + MAX_THUMB_BYTES
        await self._db.run(self._storage.vault.check_quota, user_key, estimate)

    async def store_image(
        self,
        user_key: str,
        *,
        source: str,
        fmt: str | None,
        width: int | None,
        height: int | None,
        original: bytes,
        prepared: bytes,
        thumb: bytes,
    ) -> tuple[str, str]:
        vault = self._storage.vault
        return await self._db.run(
            lambda: vault.store_image(
                user_key, source=source, fmt=fmt, width=width, height=height,
                original=original, prepared=prepared, thumb=thumb,
            )
        )  # fmt: skip

    async def record_extraction(self, user_key: str, job_id: str, raw_text: str) -> None:
        await self._db.run(self._storage.vault.record_extraction, user_key, job_id, raw_text)

    async def finish_job(self, user_key: str, job_id: str, status: str, reason: str | None) -> None:
        vault = self._storage.vault
        await self._db.run(lambda: vault.finish_job(user_key, job_id, status=status, reason=reason))

    def _price(
        self, attempts: tuple[AttemptUsage, ...]
    ) -> tuple[list[PricedAttempt], list[UsageAttempt]]:
        conn = self._storage.conn
        now = self._storage.clock.now()
        version = pricing.select(conn, self._model, now)
        priced: list[PricedAttempt] = []
        rows: list[UsageAttempt] = []
        for a in attempts:
            cost = pricing.estimate_micro(
                version, at=now, prompt_tokens=a.prompt_tokens,
                completion_tokens=a.completion_tokens, cache_hit_tokens=a.cache_hit_tokens,
                cache_miss_tokens=a.cache_miss_tokens,
            )  # fmt: skip
            priced.append(PricedAttempt(a, cost))
            rows.append(
                UsageAttempt(
                    pass_name=PASS_EXTRACTION, attempt=a.attempt, model=self._model,
                    prompt_version=PROMPT_VERSION, outcome=a.outcome, duration_ms=a.duration_ms,
                    input_tokens=a.prompt_tokens if a.usage_available else None,
                    output_tokens=a.completion_tokens if a.usage_available else None,
                    total_tokens=a.total_tokens if a.usage_available else None,
                    cache_hit_tokens=a.cache_hit_tokens, cache_miss_tokens=a.cache_miss_tokens,
                    reasoning_tokens=a.reasoning_tokens,
                    pricing_version_id=version.id if version is not None and cost is not None
                    else None,
                    estimated_cost_micro=cost,
                    currency=pricing.CURRENCY if cost is not None else None,
                )
            )  # fmt: skip
        return priced, rows

    async def record_usage(
        self, user_key: str, job_id: str | None, attempts: tuple[AttemptUsage, ...]
    ) -> list[PricedAttempt]:
        """Price every attempt; store the rows when the job exists. Returns the priced
        attempts for the usage line and the aggregates."""

        def work() -> list[PricedAttempt]:
            priced, rows = self._price(attempts)
            if job_id is not None and rows:
                self._storage.vault.record_usage(user_key, job_id, rows)
            return priced

        return await self._db.run(work)

    # ------------------------------------------------------------------ deletion

    async def soft_delete(self, user_key: str, image_id: str) -> int:
        return await self._db.run(self._storage.vault.soft_delete, user_key, [image_id])

    async def restore(self, user_key: str, image_id: str) -> int:
        return await self._db.run(self._storage.vault.restore, user_key, [image_id])

    async def purge(self, user_key: str, image_id: str) -> int:
        vault = self._storage.vault

        def work() -> int:
            if not any(i.id == image_id for i in vault.list_images(user_key, deleted=True)):
                return 0  # only items in Recently Deleted are purged from that view
            return vault.purge(user_key, [image_id])

        return await self._db.run(work)

    async def empty_trash(self, user_key: str) -> int:
        return await self._db.run(self._storage.vault.empty_trash, user_key)

    async def list_deleted(self, user_key: str) -> list[ImageInfo]:
        vault = self._storage.vault
        return await self._db.run(lambda: vault.list_images(user_key, deleted=True))

    async def delete_all(self, user_key: str) -> int:
        return await self._db.run(self._storage.vault.delete_all, user_key)

    async def tick(self) -> TickReport:
        return await self._db.run(self._storage.tick)

    async def lifetime_limit(self) -> float | None:
        return await self._db.run(self._storage.lifetime_limit)

    async def now(self) -> float:
        return self._storage.clock.now()
