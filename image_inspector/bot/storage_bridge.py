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
from image_inspector.review import prompt as review_prompt
from image_inspector.review.schema import ReviewOutput
from image_inspector.review.validate import Validation
from image_inspector.storage.db import AsyncDatabase
from image_inspector.storage.editing import ReviewService
from image_inspector.storage.records import RecordStore
from image_inspector.storage.secure import SecureStorage, TickReport
from image_inspector.storage.vault import ImageInfo, UsageAttempt
from image_inspector.vision.client import AttemptUsage
from image_inspector.workers.protocol import MAX_THUMB_BYTES

PASS_EXTRACTION: Final[str] = "extraction"  # noqa: S105 - a pass name, not a secret
PROMPT_VERSION: Final[str] = "pass1-v1"
PASS_CORRECTION: Final[str] = "correction"  # noqa: S105 - a pass name, not a secret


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
        content_hmac: str | None = None,
        source_hash: str | None = None,
        job_id: str | None = None,
    ) -> tuple[str, str]:
        vault = self._storage.vault
        return await self._db.run(
            lambda: vault.store_image(
                user_key, source=source, fmt=fmt, width=width, height=height,
                original=original, prepared=prepared, thumb=thumb,
                content_hmac=content_hmac, source_hash=source_hash, job_id=job_id,
            )
        )  # fmt: skip

    # ------------------------------------------------------------------ queue (P8)

    async def set_stage(self, user_key: str, job_id: str, stage: str) -> None:
        await self._db.run(self._storage.vault.set_stage, user_key, job_id, stage)

    async def request_cancel(self, user_key: str, job_id: str) -> None:
        await self._db.run(self._storage.vault.request_cancel, user_key, job_id)

    async def create_job(self, user_key: str, image_id: str) -> str:
        vault = self._storage.vault
        return await self._db.run(lambda: vault.create_job(user_key, image_id))

    async def find_reusable(self, user_key: str, content_hmac: str) -> tuple[str, str] | None:
        return await self._db.run(self._storage.vault.find_reusable, user_key, content_hmac)

    async def source_seen(self, source_hash: str) -> bool:
        return await self._db.run(self._storage.vault.source_seen, source_hash)

    async def recover_jobs(self) -> tuple[list[tuple[str, str, str]], int]:
        return await self._db.run(self._storage.vault.recover_jobs)

    async def read_extraction(self, user_key: str, job_id: str) -> str:
        return await self._db.run(self._storage.vault.read_extraction, user_key, job_id)

    async def read_prepared(self, user_key: str, image_id: str) -> bytes:
        return await self._db.run(self._storage.vault.read_blob, user_key, image_id, "prepared")

    async def usage_of_job(self, user_key: str, job_id: str) -> list[PricedAttempt]:
        """The stored usage rows of a job, for the usage line of a reused result."""

        def work() -> list[PricedAttempt]:
            rows = self._storage.conn.execute(
                "SELECT attempt, outcome, duration_ms, input_tokens, output_tokens,"
                " total_tokens, cache_hit_tokens, cache_miss_tokens, reasoning_tokens,"
                " estimated_cost_micro FROM token_usage WHERE job_id = ? AND user_key = ?"
                " AND pass = ? ORDER BY attempt",
                (job_id, user_key, PASS_EXTRACTION),
            ).fetchall()
            return [
                PricedAttempt(
                    AttemptUsage(int(r[0]), str(r[1]), int(r[2]), r[3], r[4], r[5], r[6], r[7],
                                 r[8]),
                    r[9],
                )
                for r in rows
            ]  # fmt: skip

        return await self._db.run(work)

    async def queue_state(self, name: str) -> str | None:
        def work() -> str | None:
            row = self._storage.conn.execute(
                "SELECT value FROM queue_state WHERE name = ?", (name,)
            ).fetchone()
            return str(row[0]) if row else None

        return await self._db.run(work)

    async def set_queue_state(self, name: str, value: str) -> None:
        def work() -> None:  # one autocommit statement
            self._storage.conn.execute(
                "INSERT INTO queue_state (name, value) VALUES (?, ?)"
                " ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                (name, value),
            )

        await self._db.run(work)

    async def record_extraction(self, user_key: str, job_id: str, raw_text: str) -> None:
        await self._db.run(self._storage.vault.record_extraction, user_key, job_id, raw_text)

    async def finish_job(
        self,
        user_key: str,
        job_id: str,
        status: str,
        reason: str | None,
        stage: str | None = None,
        pass2: str | None = None,
    ) -> None:
        vault = self._storage.vault
        await self._db.run(
            lambda: vault.finish_job(
                user_key, job_id, status=status, reason=reason, stage=stage, pass2=pass2
            )
        )

    # ------------------------------------------------------------------ pass 2 (P9)

    async def store_review(
        self, user_key: str, job_id: str, review: ReviewOutput, check: Validation
    ) -> list[str]:
        store = RecordStore(self._storage.vault)
        return await self._db.run(
            lambda: store.store_review(
                user_key, job_id, review, check, prompt_version=review_prompt.PROMPT_VERSION
            )
        )

    async def store_review_failure(
        self, user_key: str, job_id: str, *, status: str, reason: str
    ) -> None:
        store = RecordStore(self._storage.vault)
        await self._db.run(
            lambda: store.store_review_failure(
                user_key, job_id, status=status, reason=reason,
                prompt_version=review_prompt.PROMPT_VERSION,
            )
        )  # fmt: skip

    async def read_correction(self, user_key: str, job_id: str) -> tuple[str, str] | None:
        store = RecordStore(self._storage.vault)
        return await self._db.run(lambda: store.read_correction(user_key, job_id))

    def _price(
        self, attempts: tuple[AttemptUsage, ...], pass_name: str = PASS_EXTRACTION
    ) -> tuple[list[PricedAttempt], list[UsageAttempt]]:
        prompt_version = (
            PROMPT_VERSION if pass_name == PASS_EXTRACTION else review_prompt.PROMPT_VERSION
        )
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
                    pass_name=pass_name, attempt=a.attempt, model=self._model,
                    prompt_version=prompt_version, outcome=a.outcome, duration_ms=a.duration_ms,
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
        self,
        user_key: str,
        job_id: str | None,
        attempts: tuple[AttemptUsage, ...],
        pass_name: str = PASS_EXTRACTION,
    ) -> list[PricedAttempt]:
        """Price every attempt; store the rows when the job exists. Returns the priced
        attempts for the usage line and the aggregates."""

        def work() -> list[PricedAttempt]:
            priced, rows = self._price(attempts, pass_name)
            if job_id is not None and rows:
                self._storage.vault.record_usage(user_key, job_id, rows)
            return priced

        return await self._db.run(work)

    async def api_jobs(self) -> list[tuple[str, str, str]]:
        return await self._db.run(self._storage.vault.api_jobs)

    async def cancel_requests(self) -> list[tuple[str, str, str]]:
        return await self._db.run(self._storage.vault.cancel_requests)

    async def cancel_queued(self, user_key: str, job_id: str) -> bool:
        return await self._db.run(self._storage.vault.cancel_queued, user_key, job_id)

    async def needs_review_count(self, user_key: str) -> int:
        """Images that need the user's review (P10); edited in the Mini App only."""
        service = ReviewService(self._storage.vault)
        return await self._db.run(service.needs_review_count, user_key)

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
