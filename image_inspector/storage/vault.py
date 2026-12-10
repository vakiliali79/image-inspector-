"""Per-user encrypted content and the deletion lifecycle (Plan §7, §8.1-§8.3, §8.6).

Every public method takes ``user_key`` and every query is scoped by it; there is no
unscoped data-access function. Content (blobs, texts) is AES-256-GCM ciphertext under the
per-image key, with an AAD that binds the internal account ID, the image ID and the exact
place (table, column, row, or blob kind and ID), so a ciphertext copied elsewhere fails.

Runs on the database thread that owns the connection.
"""

import contextlib
import json
import logging
import secrets
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Final, Literal

from image_inspector import epochs
from image_inspector.clock import Clock
from image_inspector.crypto import aead
from image_inspector.errors import StorageError
from image_inspector.log_fields import EnumField, IntField
from image_inspector.logging_setup import declare_event, log_event
from image_inspector.storage.blobs import BlobStore, new_blob_id
from image_inspector.storage.keys import KeyService
from image_inspector.storage.ledger import Ledger

logger = logging.getLogger("image_inspector.storage")

BlobKind = Literal["original", "prepared", "thumb"]
BLOB_KINDS: Final[tuple[BlobKind, ...]] = ("original", "prepared", "thumb")
DEFAULT_QUOTA_BYTES: Final[int] = 2 * 1024**3

declare_event(
    "purge",
    scope=EnumField({"image", "user"}),
    reason=EnumField({"permanent", "empty_trash", "expiry", "delete_all", "replay", "roll"}),
    count=IntField(0, 10**9),
)
declare_event("orphan_blobs_removed", count=IntField(0, 10**9))


OPEN_STAGES: Final[frozenset[str]] = frozenset({"queued", "pass1", "pass2", "persisting"})
FINAL_STAGES: Final[frozenset[str]] = frozenset({"completed", "failed", "cancelled", "interrupted"})


class DuplicateSourceError(StorageError):
    """The Telegram message of this job was already accepted (P8 idempotency)."""


def blob_aad(account_id: str, image_id: str, kind: str, blob_id: str) -> bytes:
    return aead.aad("blob", account_id, image_id, kind, blob_id)


def content_aad(account_id: str, image_id: str, table: str, column: str, row_id: str) -> bytes:
    return aead.aad("content", account_id, image_id, table, column, row_id)


def delete_image_rows(conn: sqlite3.Connection, image_id: str, user_key: str | None) -> list[str]:
    """Inside a transaction: the image's key rows and all of its rows (cascade).
    Returns its blob IDs. ``user_key`` None only for ledger replay and restore."""
    params: tuple[str, ...] = (image_id,) if user_key is None else (image_id, user_key)
    scope = "" if user_key is None else " AND user_key = ?"
    row = conn.execute(
        "SELECT blob_original, blob_prepared, blob_thumb FROM images WHERE id = ?" + scope,  # noqa: S608 - fixed fragments
        params,
    ).fetchone()
    conn.execute(
        "DELETE FROM key_store WHERE scope = 'image' AND owner_id = ?" + scope,  # noqa: S608
        params,
    )
    conn.execute("DELETE FROM images WHERE id = ?" + scope, params)  # noqa: S608
    return [str(b) for b in row] if row else []


_USER_TABLES: Final[tuple[str, ...]] = (
    "key_store", "images", "export_items", "exports", "user_settings", "user_daily_usage",
    "events", "users",
)  # fmt: skip


def delete_user_rows(conn: sqlite3.Connection, user_key: str) -> list[str]:
    """Inside a transaction: every row of the user. Returns all of the user's blob IDs."""
    blob_ids = [
        str(b)
        for row in conn.execute(
            "SELECT blob_original, blob_prepared, blob_thumb FROM images WHERE user_key = ?",
            (user_key,),
        ).fetchall()
        for b in row
    ]
    for table in _USER_TABLES:
        conn.execute(f"DELETE FROM {table} WHERE user_key = ?", (user_key,))  # noqa: S608
    return blob_ids


def apply_tombstones(
    conn: sqlite3.Connection, tombstones: set[tuple[str, str]]
) -> tuple[int, int, list[str]]:
    """Inside a transaction: apply every tombstone (keys first, then rows). Returns
    (images, users, blob IDs to unlink)."""
    image_targets = {t for s, t in tombstones if s == "image"}
    user_targets = {t for s, t in tombstones if s == "user"}
    blob_ids: list[str] = []
    images = users = 0
    conn.execute(
        "DELETE FROM key_store WHERE scope = 'image' AND owner_id IN"
        " (SELECT value FROM json_each(?))",
        (json.dumps(sorted(image_targets)),),
    )
    for (image_id,) in conn.execute("SELECT id FROM images").fetchall():
        if image_id in image_targets:
            blob_ids += delete_image_rows(conn, str(image_id), None)
            images += 1
    conn.execute(
        "DELETE FROM key_store WHERE scope = 'image' AND owner_id NOT IN (SELECT id FROM images)"
    )
    for user_key, account in conn.execute("SELECT user_key, account_id FROM users").fetchall():
        if account in user_targets:
            blob_ids += delete_user_rows(conn, str(user_key))
            users += 1
    return images, users, blob_ids


def tombstoned_remaining(conn: sqlite3.Connection, tombstones: set[tuple[str, str]]) -> int:
    """How many tombstoned IDs still have a key or a row (must be 0 after replay)."""
    count = 0
    for scope, target in tombstones:
        if scope == "image":
            count += conn.execute(
                "SELECT (SELECT COUNT(*) FROM images WHERE id = ?)"
                " + (SELECT COUNT(*) FROM key_store WHERE scope = 'image' AND owner_id = ?)",
                (target, target),
            ).fetchone()[0]
        else:
            count += conn.execute(
                "SELECT COUNT(*) FROM users WHERE account_id = ?", (target,)
            ).fetchone()[0]
    return int(count)


class QuotaExceededError(StorageError):
    """The upload would exceed the user's storage quota (Plan §7.5)."""


@dataclass(frozen=True)
class ImageInfo:
    id: str
    received_at: float
    source: str
    format: str | None
    width: int | None
    height: int | None
    stored_bytes: int
    deleted_at: float | None
    purge_after: float | None


@dataclass(frozen=True)
class UsageAttempt:
    """One request to the image processor (Plan §9.1); counts are None when unreported."""

    pass_name: str
    attempt: int
    model: str
    prompt_version: str
    outcome: str
    duration_ms: int
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    cache_hit_tokens: int | None
    cache_miss_tokens: int | None
    reasoning_tokens: int | None
    pricing_version_id: int | None
    estimated_cost_micro: int | None
    currency: str | None

    @property
    def usage_available(self) -> bool:
        return self.input_tokens is not None and self.output_tokens is not None


@dataclass
class ReplayReport:
    images: int = 0
    users: int = 0
    blobs: int = 0
    head_advanced: bool = False


@dataclass
class Vault:
    conn: sqlite3.Connection
    keys: KeyService
    blobs: BlobStore
    ledger: Ledger
    clock: Clock
    quota_bytes: int = DEFAULT_QUOTA_BYTES
    # Test hook (Plan §8.7: a crash injected after each purge step).
    fault: Callable[[str], None] | None = None
    _tx_depth: int = field(default=0)

    # ------------------------------------------------------------------ helpers

    @contextlib.contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
            self.conn.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                self.conn.execute("ROLLBACK")
            raise

    def _fault(self, point: str) -> None:
        if self.fault is not None:
            self.fault(point)

    def _image_row(self, user_key: str, image_id: str) -> sqlite3.Row | tuple[object, ...]:
        row = self.conn.execute(
            "SELECT blob_original, blob_prepared, blob_thumb, deleted_at FROM images"
            " WHERE id = ? AND user_key = ?",
            (image_id, user_key),
        ).fetchone()
        if row is None:
            raise StorageError("image not found")
        return row  # type: ignore[no-any-return]

    def _set_head(self, seq: int, mac: str) -> None:
        self.conn.execute("UPDATE ledger_head SET seq = ?, mac = ? WHERE id = 1", (seq, mac))

    # ------------------------------------------------------------------ quota

    def quota_used(self, user_key: str) -> int:
        """Encrypted sizes of every image not yet purged, Recently Deleted included, plus the
        stored texts (Plan §7.5)."""
        images = self.conn.execute(
            "SELECT COALESCE(SUM(stored_bytes), 0) FROM images WHERE user_key = ?", (user_key,)
        ).fetchone()[0]
        texts = self.conn.execute(
            "SELECT COALESCE(SUM(length(raw_text)), 0) FROM extraction_texts WHERE user_key = ?",
            (user_key,),
        ).fetchone()[0]
        return int(images) + int(texts)

    def check_quota(self, user_key: str, incoming_bytes: int) -> None:
        """Raise :class:`QuotaExceededError` before any processing (no request, no cost).
        ``incoming_bytes`` is an upper estimate of the new image's stored size."""
        if self.quota_used(user_key) + incoming_bytes > self.quota_bytes:
            raise QuotaExceededError("storage quota exceeded")

    # ------------------------------------------------------------------ storing

    def store_image(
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
        """Encrypt and persist an image and open a processing job in stage ``queued``.
        Returns (image_id, job_id). The original bytes are stored exactly as received.

        ``source_hash`` (keyed hash of chat and message ID, P8) is inserted into
        ``job_sources`` in the same transaction: a second delivery of the same message
        fails with :class:`DuplicateSourceError` and stores nothing."""
        image_id = secrets.token_hex(16)
        job_id = job_id or secrets.token_hex(16)
        now = self.clock.now()
        blob_ids = {kind: new_blob_id() for kind in BLOB_KINDS}
        written: list[str] = []
        try:
            with self._tx() as conn:
                self.keys.ensure_user(user_key)
                account, key = self.keys.create_image_key(user_key, image_id)
                sizes: dict[str, int] = {}
                for kind, data in (("original", original), ("prepared", prepared),
                                   ("thumb", thumb)):  # fmt: skip
                    blob_id = blob_ids[kind]  # type: ignore[index]
                    sealed = aead.seal(key, data, blob_aad(account, image_id, kind, blob_id))
                    sizes[kind] = self.blobs.put(blob_id, sealed)
                    written.append(blob_id)
                stored = sum(sizes.values())
                if self.quota_used(user_key) + stored > self.quota_bytes:
                    raise QuotaExceededError("storage quota exceeded")
                conn.execute(
                    "INSERT INTO images (id, user_key, received_at, source, format, width, height,"
                    " original_bytes, prepared_bytes, thumb_bytes, stored_bytes, blob_original,"
                    " blob_prepared, blob_thumb, content_hmac)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (image_id, user_key, now, source, fmt, width, height, len(original),
                     len(prepared), len(thumb), stored, blob_ids["original"],
                     blob_ids["prepared"], blob_ids["thumb"], content_hmac),
                )  # fmt: skip
                conn.execute(
                    "INSERT INTO processing_jobs (id, user_key, image_id, stage, queued_at,"
                    " status, content_hmac) VALUES (?, ?, ?, 'queued', ?, 'pending', ?)",
                    (job_id, user_key, image_id, now, content_hmac),
                )
                if source_hash is not None:
                    try:
                        conn.execute(
                            "INSERT INTO job_sources (source_hash, user_key, job_id)"
                            " VALUES (?, ?, ?)",
                            (source_hash, user_key, job_id),
                        )
                    except sqlite3.IntegrityError:
                        raise DuplicateSourceError("message already processed") from None
        except BaseException:
            for blob_id in written:
                with contextlib.suppress(StorageError):
                    self.blobs.delete(blob_id)
            raise
        return image_id, job_id

    def _job_image(self, user_key: str, job_id: str) -> str:
        row = self.conn.execute(
            "SELECT image_id FROM processing_jobs WHERE id = ? AND user_key = ?",
            (job_id, user_key),
        ).fetchone()
        if row is None:
            raise StorageError("job not found")
        return str(row[0])

    def record_extraction(self, user_key: str, job_id: str, raw_text: str) -> None:
        """Store the pass-1 text exactly as decoded from the response (Plan §3.3).
        Immutable: a second call for the same job fails."""
        image_id = self._job_image(user_key, job_id)
        account, key = self.keys.image_key(user_key, image_id)
        sealed = aead.seal(
            key, raw_text.encode("utf-8"),
            content_aad(account, image_id, "extraction_texts", "raw_text", job_id),
        )  # fmt: skip
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO extraction_texts (job_id, user_key, raw_text, received_at)"
                " VALUES (?, ?, ?, ?)",
                (job_id, user_key, sealed, self.clock.now()),
            )

    def read_extraction(self, user_key: str, job_id: str) -> str:
        image_id = self._job_image(user_key, job_id)
        row = self.conn.execute(
            "SELECT raw_text FROM extraction_texts WHERE job_id = ? AND user_key = ?",
            (job_id, user_key),
        ).fetchone()
        if row is None:
            raise StorageError("text not found")
        account, key = self.keys.image_key(user_key, image_id)
        try:
            return aead.open_sealed(
                key, bytes(row[0]),
                content_aad(account, image_id, "extraction_texts", "raw_text", job_id),
            ).decode("utf-8")  # fmt: skip
        except aead.CryptoError:
            raise StorageError("text damaged") from None

    def finish_job(
        self,
        user_key: str,
        job_id: str,
        *,
        status: str,
        reason: str | None,
        stage: str | None = None,
        pass2: str | None = None,
    ) -> None:
        """Close a job. ``stage`` defaults to ``completed`` for ``ok`` and ``failed``
        otherwise; ``cancelled`` and ``interrupted`` are passed explicitly (Plan §19.1).
        ``pass2``: the pass-2 outcome (``ok``, ``failed``, ``unusable``, ``skipped``)."""
        if pass2 is not None and pass2 not in ("ok", "failed", "unusable", "skipped"):
            raise StorageError("invalid pass-2 state")
        final = stage or ("completed" if status == "ok" else "failed")
        if final not in FINAL_STAGES:
            raise StorageError("invalid job stage")
        with self._tx() as conn:
            conn.execute(
                "UPDATE processing_jobs SET stage = ?, status = ?, technical_reason = ?,"
                " finished_at = ?, pass1_state = CASE WHEN ? = 'ok' THEN 'ok'"
                " WHEN pass1_state = 'sent' OR ? = 'failed' THEN 'failed' ELSE pass1_state END,"
                " pass2_state = COALESCE(?, pass2_state)"
                " WHERE id = ? AND user_key = ?",
                (final, status, reason, self.clock.now(), status, final, pass2, job_id, user_key),
            )  # fmt: skip

    def set_stage(self, user_key: str, job_id: str, stage: str) -> None:
        """Move an open job to an intermediate stage (``queued``, ``pass1``, ``pass2``,
        ``persisting``). Finished jobs are never changed (Plan §19.7)."""
        if stage not in OPEN_STAGES:
            raise StorageError("invalid job stage")
        with self._tx() as conn:
            conn.execute(
                "UPDATE processing_jobs SET stage = ?,"
                " started_at = CASE WHEN ? = 'pass1'"
                " THEN COALESCE(started_at, ?) ELSE started_at END,"
                " pass1_state = CASE WHEN ? = 'pass1' THEN 'sent'"
                " WHEN ? = 'pass2' THEN 'ok' ELSE pass1_state END,"
                " pass2_state = CASE WHEN ? = 'pass2' THEN 'sent' ELSE pass2_state END"
                " WHERE id = ? AND user_key = ? AND stage NOT IN ('completed', 'failed',"
                " 'cancelled', 'interrupted')",
                (stage, stage, self.clock.now(), stage, stage, stage, job_id, user_key),
            )

    def request_cancel(self, user_key: str, job_id: str) -> None:
        with self._tx() as conn:
            conn.execute(
                "UPDATE processing_jobs SET cancel_requested = 1 WHERE id = ? AND user_key = ?",
                (job_id, user_key),
            )

    def create_job(
        self, user_key: str, image_id: str, *, reused_from: str | None = None,
        requested_by: str = "bot",
    ) -> str:  # fmt: skip
        """A new job for an image already stored (explicit re-analysis, D14). A job
        ``requested_by='api'`` is run by the bot (the API never calls the processor)."""
        if self._image_row(user_key, image_id)[3] is not None:
            raise StorageError("image not found")  # in Recently Deleted: never re-analysed
        job_id = secrets.token_hex(16)
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO processing_jobs (id, user_key, image_id, stage, queued_at, status,"
                " reused_from, requested_by) VALUES (?, ?, ?, 'queued', ?, 'pending', ?, ?)",
                (job_id, user_key, image_id, self.clock.now(), reused_from, requested_by),
            )
        return job_id

    def api_jobs(self) -> list[tuple[str, str, str]]:
        """Queued jobs recorded by the API, oldest first: (user_key, job_id, image_id)."""
        rows = self.conn.execute(
            "SELECT j.user_key, j.id, j.image_id FROM processing_jobs j JOIN images i"
            " ON i.id = j.image_id AND i.user_key = j.user_key WHERE j.requested_by = 'api'"
            " AND j.stage = 'queued' AND j.cancel_requested = 0 AND i.deleted_at IS NULL"
            " ORDER BY j.queued_at LIMIT 100"
        ).fetchall()
        return [(str(r[0]), str(r[1]), str(r[2])) for r in rows]

    def cancel_requests(self) -> list[tuple[str, str, str]]:
        """Unfinished jobs with a cancel request: (user_key, job_id, stage)."""
        rows = self.conn.execute(
            "SELECT user_key, id, stage FROM processing_jobs WHERE cancel_requested = 1"
            " AND stage IN ('queued', 'pass1', 'pass2', 'persisting')"
        ).fetchall()
        return [(str(r[0]), str(r[1]), str(r[2])) for r in rows]

    def cancel_queued(self, user_key: str, job_id: str) -> bool:
        """Cancel a job that never left the queue (nothing was sent)."""
        with self._tx() as conn:
            return bool(
                conn.execute(
                    "UPDATE processing_jobs SET stage = 'cancelled', status = 'cancelled',"
                    " pass2_state = 'skipped', finished_at = ? WHERE id = ? AND user_key = ?"
                    " AND stage = 'queued'",
                    (self.clock.now(), job_id, user_key),
                ).rowcount
            )

    def find_reusable(self, user_key: str, content_hmac: str) -> tuple[str, str] | None:
        """(image_id, job_id) of this user's newest **active** image with identical bytes
        and a completed pass 1. Deleted or purged images are never reused (§19.5)."""
        row = self.conn.execute(
            "SELECT i.id, j.id FROM images i JOIN processing_jobs j"
            " ON j.image_id = i.id AND j.user_key = i.user_key"
            " JOIN extraction_texts t ON t.job_id = j.id AND t.user_key = j.user_key"
            " WHERE i.user_key = ? AND i.content_hmac = ? AND i.deleted_at IS NULL"
            " AND j.status = 'ok' ORDER BY j.finished_at DESC LIMIT 1",
            (user_key, content_hmac),
        ).fetchone()
        return (str(row[0]), str(row[1])) if row else None

    def source_seen(self, source_hash: str) -> bool:
        return (
            self.conn.execute(
                "SELECT 1 FROM job_sources WHERE source_hash = ?", (source_hash,)
            ).fetchone()
            is not None
        )

    def recover_jobs(self) -> tuple[list[tuple[str, str, str]], int]:
        """Start-up recovery (Plan §19.7). Jobs still ``queued`` (stored, nothing sent)
        are returned for re-queueing as (user_key, job_id, image_id); jobs whose request
        may have been sent (``pass1``/``pass2``/``persisting``, legacy ``processing``)
        without a stored result become ``interrupted`` and are never re-sent."""
        now = self.clock.now()
        with self._tx() as conn:
            requeue = [
                (str(r[0]), str(r[1]), str(r[2]))
                for r in conn.execute(
                    "SELECT j.user_key, j.id, j.image_id FROM processing_jobs j JOIN images i"
                    " ON i.id = j.image_id AND i.user_key = j.user_key"
                    " WHERE j.stage = 'queued' AND i.deleted_at IS NULL ORDER BY j.queued_at"
                ).fetchall()
            ]
            interrupted = conn.execute(
                "UPDATE processing_jobs SET stage = 'interrupted', status = 'interrupted',"
                " technical_reason = 'E_INTERRUPTED', finished_at = ?,"
                " pass1_state = CASE WHEN pass1_state = 'ok' THEN 'ok' ELSE 'unknown' END"
                " WHERE stage IN ('pass1', 'pass2', 'persisting', 'processing')",
                (now,),
            ).rowcount
            conn.execute(
                "UPDATE processing_jobs SET stage = 'cancelled', status = 'cancelled',"
                " finished_at = ? WHERE stage = 'queued' AND image_id IN"
                " (SELECT id FROM images WHERE deleted_at IS NOT NULL)",
                (now,),
            )
        return requeue, interrupted

    def job_state(self, user_key: str, job_id: str) -> tuple[str, str] | None:
        row = self.conn.execute(
            "SELECT stage, status FROM processing_jobs WHERE id = ? AND user_key = ?",
            (job_id, user_key),
        ).fetchone()
        return (str(row[0]), str(row[1])) if row else None

    def record_usage(self, user_key: str, job_id: str, attempts: list[UsageAttempt]) -> None:
        now = self.clock.now()
        with self._tx() as conn:
            for a in attempts:
                conn.execute(
                    "INSERT INTO token_usage (id, user_key, job_id, pass, attempt, model,"
                    " prompt_version, outcome, duration_ms, input_tokens, output_tokens,"
                    " total_tokens, cache_hit_tokens, cache_miss_tokens, reasoning_tokens,"
                    " usage_available, pricing_version_id, estimated_cost_micro, currency,"
                    " created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (secrets.token_hex(16), user_key, job_id, a.pass_name, a.attempt, a.model,
                     a.prompt_version, a.outcome, a.duration_ms, a.input_tokens,
                     a.output_tokens, a.total_tokens, a.cache_hit_tokens, a.cache_miss_tokens,
                     a.reasoning_tokens, int(a.usage_available), a.pricing_version_id,
                     a.estimated_cost_micro, a.currency, now),
                )  # fmt: skip

    def read_blob(self, user_key: str, image_id: str, kind: BlobKind) -> bytes:
        row = self._image_row(user_key, image_id)
        blob_id = str(row[BLOB_KINDS.index(kind)])
        account, key = self.keys.image_key(user_key, image_id)
        try:
            return aead.open_sealed(
                key, self.blobs.get(blob_id), blob_aad(account, image_id, kind, blob_id)
            )
        except aead.CryptoError:
            raise StorageError("blob damaged") from None

    # ------------------------------------------------------------------ listing

    def list_images(self, user_key: str, *, deleted: bool) -> list[ImageInfo]:
        rows = self.conn.execute(
            "SELECT id, received_at, source, format, width, height, stored_bytes, deleted_at,"
            " purge_after FROM images WHERE user_key = ? AND (deleted_at IS NOT NULL) = ?"
            " ORDER BY received_at DESC, id",
            (user_key, int(deleted)),
        ).fetchall()
        return [ImageInfo(*r) for r in rows]

    def count_images(self, user_key: str) -> tuple[int, int]:
        row = self.conn.execute(
            "SELECT COALESCE(SUM(deleted_at IS NULL), 0), COALESCE(SUM(deleted_at IS NOT NULL), 0)"
            " FROM images WHERE user_key = ?",
            (user_key,),
        ).fetchone()
        return int(row[0]), int(row[1])

    # ------------------------------------------------------------------ Recently Deleted

    @staticmethod
    def _audit_image(conn: sqlite3.Connection, user_key: str, image_id: str, action: str,
                     now: float) -> None:  # fmt: skip
        """Content-free audit row (no old or new value) for an image-level action (P10)."""
        conn.execute(
            "INSERT INTO audit_events (user_key, image_id, subject_type, subject_id, action,"
            " at) VALUES (?, ?, 'image', ?, ?, ?)",
            (user_key, image_id, image_id, action, now),
        )

    def soft_delete(self, user_key: str, image_ids: list[str]) -> int:
        now = self.clock.now()
        changed = 0
        with self._tx() as conn:
            for image_id in image_ids:
                if conn.execute(
                    "UPDATE images SET deleted_at = ?, purge_after = ? WHERE id = ? AND"
                    " user_key = ? AND deleted_at IS NULL",
                    (now, now + epochs.TRASH_RETENTION, image_id, user_key),
                ).rowcount:
                    self._audit_image(conn, user_key, image_id, "delete", now)
                    changed += 1
        return changed

    def restore(self, user_key: str, image_ids: list[str]) -> int:
        now = self.clock.now()
        changed = 0
        with self._tx() as conn:
            for image_id in image_ids:
                if conn.execute(
                    "UPDATE images SET deleted_at = NULL, purge_after = NULL WHERE id = ? AND"
                    " user_key = ? AND deleted_at IS NOT NULL",
                    (image_id, user_key),
                ).rowcount:
                    self._audit_image(conn, user_key, image_id, "restore", now)
                    changed += 1
        return changed

    def request_purge(self, user_key: str, image_ids: list[str]) -> int:
        """API side of a permanent delete (Plan §14.1): the image becomes inaccessible at
        once (in Recently Deleted, due now) and the bot, the only writer of the deletion
        ledger, purges it at its next maintenance tick."""
        now = self.clock.now()
        changed = 0
        with self._tx() as conn:
            for image_id in image_ids:
                if conn.execute(
                    "UPDATE images SET deleted_at = COALESCE(deleted_at, ?), purge_after = ?"
                    " WHERE id = ? AND user_key = ? AND (purge_after IS NULL OR purge_after > ?)",
                    (now, now, image_id, user_key, now),
                ).rowcount:
                    self._audit_image(conn, user_key, image_id, "permanent_delete", now)
                    changed += 1
        return changed

    def request_delete_all(self, user_key: str) -> bool:
        """API side of "delete all my data" (Plan §8.1). Every image becomes inaccessible at
        once; the bot completes the deletion (ledger, keys, all rows) at its next tick.
        Without stored content (no ``users`` row, nothing in the ledger) the remaining rows
        are deleted here. Returns True when the bot has to complete it."""
        now = self.clock.now()
        with self._tx() as conn:
            known = conn.execute(
                "UPDATE users SET deletion_state = 'deleting' WHERE user_key = ?", (user_key,)
            ).rowcount
            if known:
                conn.execute(
                    "UPDATE images SET deleted_at = COALESCE(deleted_at, ?), purge_after = ?"
                    " WHERE user_key = ?",
                    (now, now, user_key),
                )
            else:
                delete_user_rows(conn, user_key)
        return bool(known)

    def complete_deletions(self) -> int:
        """Bot: finish every "delete all" recorded by the API. Returns the users done."""
        users = [
            str(r[0])
            for r in self.conn.execute(
                "SELECT user_key FROM users WHERE deletion_state = 'deleting'"
            ).fetchall()
        ]
        for user_key in users:
            self.delete_all(user_key)
        return len(users)

    # ------------------------------------------------------------------ purge (Plan §8.3)

    def _delete_image_rows(self, image_id: str, user_key: str | None) -> list[str]:
        return delete_image_rows(self.conn, image_id, user_key)

    def _unlink(self, blob_ids: list[str]) -> int:
        removed = 0
        for blob_id in blob_ids:
            with contextlib.suppress(StorageError):
                removed += int(self.blobs.delete(blob_id))
        return removed

    def purge(self, user_key: str, image_ids: list[str], *, reason: str = "permanent") -> int:
        """Permanently delete images (single delete or empty Recently Deleted)."""
        purged = 0
        for image_id in image_ids:
            self._image_row(user_key, image_id)  # ownership check: raises if not the user's
            # 1. Tombstone first, both copies, fsync.
            seq, mac = self.ledger.append("image", image_id, self.clock.now())
            self._fault("after_ledger")
            # 2. One transaction: key row, all rows, new ledger head. G1 holds at commit.
            with self._tx():
                blob_ids = self._delete_image_rows(image_id, user_key)
                self._set_head(seq, mac)
                self._fault("before_commit")
            self._fault("after_commit")
            # 3. Unlink the blobs.
            self._unlink(blob_ids)
            self._fault("after_unlink")
            purged += 1
        if purged:
            self.keys.forget_user(user_key)
            # 4. Hygiene only (not erasure, Plan §8.0).
            self.checkpoint()
            # 5. Content-free event.
            log_event(logger, logging.INFO, "purge", scope="image", reason=reason, count=purged)
        return purged

    def empty_trash(self, user_key: str) -> int:
        ids = [i.id for i in self.list_images(user_key, deleted=True)]
        return self.purge(user_key, ids, reason="empty_trash")

    def auto_purge(self) -> int:
        """Purge everything whose ``purge_after`` has passed (idempotent, resumable)."""
        rows = self.conn.execute(
            "SELECT user_key, id FROM images WHERE purge_after IS NOT NULL AND purge_after <= ?"
            " ORDER BY purge_after",
            (self.clock.now(),),
        ).fetchall()
        total = 0
        for user_key, image_id in rows:
            total += self.purge(str(user_key), [str(image_id)], reason="expiry")
        return total

    def _delete_user_rows(self, user_key: str) -> list[str]:
        return delete_user_rows(self.conn, user_key)

    def delete_all(self, user_key: str) -> int:
        """Delete every piece of the user's data at once (Plan §8.1, §8.3). Returns the
        number of images removed. Returns only after step 2 committed and step 3 ran."""
        account = self.keys.account_id(user_key)
        if account is not None:
            seq, mac = self.ledger.append("user", account, self.clock.now())
            self._fault("after_ledger")
        with self._tx() as conn:
            images = int(
                conn.execute("SELECT COUNT(*) FROM images WHERE user_key = ?", (user_key,))
                .fetchone()[0]
            )  # fmt: skip
            blob_ids = self._delete_user_rows(user_key)
            if account is not None:
                self._set_head(seq, mac)
            self._fault("before_commit")
        self._fault("after_commit")
        self.keys.forget_user(user_key)
        self.keys.clear_cache()
        self._unlink(blob_ids)
        self._fault("after_unlink")
        self.checkpoint()
        log_event(logger, logging.INFO, "purge", scope="user", reason="delete_all", count=images)
        return images

    def checkpoint(self) -> bool:
        try:
            busy, frames, _ = self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        except sqlite3.Error:
            return False
        return int(busy) == 0 and int(frames) == 0

    # ------------------------------------------------------------------ replay (§8.6)

    def replay(
        self, tombstones: set[tuple[str, str]], ledger_head: tuple[int, str]
    ) -> ReplayReport:
        """Apply every tombstone whose key, rows or blobs still exist (start-up replay, also
        the completion of a purge interrupted by a crash). Never needs the KMS."""
        report = ReplayReport()
        with self._tx():
            report.images, report.users, blob_ids = apply_tombstones(self.conn, tombstones)
            seq, _ = self.keys.ledger_head()
            if ledger_head[0] > seq:
                self._set_head(*ledger_head)
                report.head_advanced = True
        report.blobs = self._unlink(blob_ids)
        report.blobs += self.sweep_orphans()
        if report.images or report.users:
            self.keys.clear_cache()
            self.checkpoint()
            log_event(logger, logging.INFO, "purge", scope="image", reason="replay",
                      count=report.images)  # fmt: skip
            if report.users:
                log_event(logger, logging.INFO, "purge", scope="user", reason="replay",
                          count=report.users)  # fmt: skip
        return report

    def sweep_orphans(self) -> int:
        """Remove blobs no image row references, and interrupted writes. Runs on the
        database thread, which also writes blobs, so no store is in flight."""
        referenced = {
            str(b)
            for row in self.conn.execute(
                "SELECT blob_original, blob_prepared, blob_thumb FROM images"
            ).fetchall()
            for b in row
        }
        removed = self.blobs.remove_temporaries()
        orphans = [b for b in self.blobs.ids() if b not in referenced]
        removed += self._unlink(orphans)
        if orphans:
            log_event(logger, logging.INFO, "orphan_blobs_removed", count=len(orphans))
        return removed

    def has_user_content(self) -> bool:
        return bool(
            self.conn.execute(
                "SELECT EXISTS (SELECT 1 FROM users) OR EXISTS (SELECT 1 FROM images)"
            ).fetchone()[0]
        )
