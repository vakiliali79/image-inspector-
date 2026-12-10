"""Export lifecycle in the API process (Plan §22.2; P12).

* **One export per user at a time**, with an image cap and a size cap.
* **Generation** runs as a background task: the selection is read and decrypted in the
  database thread, the ZIP is built in memory (plaintext never touches a disk), sealed with
  a fresh per-export AES-GCM key and written to ``DATA_DIR/exports/`` (mode ``0600``, random
  name) through a temporary file that is renamed only when complete.
* **The per-export key lives only in this process's memory.** A restart therefore makes
  every export file unreadable; :meth:`ExportManager.start` deletes them and marks the rows.
* **Download** uses a random single-use link valid for 10 minutes, bound to the account
  that requested it. Only a SHA-256 of the token is kept; the token is never logged.
* **Cleanup:** the file and key are deleted when the link is used, at link expiry, on
  cancel, when any included image is deleted (checked by the sweeper and before every
  download), at delete-all, and in any case one hour after the request.
* The export history (time, selection description, parts, counts, status, failure code —
  never content) stays in ``exports`` until delete-all.
"""

import asyncio
import contextlib
import errno
import hashlib
import json
import logging
import os
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from image_inspector.clock import Clock
from image_inspector.crypto import aead
from image_inspector.errors import StorageError
from image_inspector.export.builder import (
    ExportTooLargeError,
    Selection,
    collect,
    package,
    parts_mask,
    parts_of,
)
from image_inspector.export.spec import ExportSpec, estimated_image_bytes, resolve
from image_inspector.log_fields import EnumField, IntField
from image_inspector.logging_setup import declare_event, log_event
from image_inspector.storage.db import AsyncDatabase
from image_inspector.storage.editing import ConflictError, NotFoundError
from image_inspector.storage.secure import SecureStorage
from image_inspector.webapi.queries import _iso as iso

logger = logging.getLogger(__name__)

EXPORTS_DIRNAME: Final[str] = "exports"
LINK_SECONDS: Final[float] = 600.0
MAX_AGE_SECONDS: Final[float] = 3600.0
SWEEP_SECONDS: Final[float] = 30.0
ACTIVE: Final[tuple[str, ...]] = ("queued", "building", "ready")
FINAL: Final[frozenset[str]] = frozenset(
    {"downloaded", "expired", "cancelled", "failed", "removed"}
)
FAILURES: Final[frozenset[str]] = frozenset(
    {"too_large", "disk_full", "storage", "internal", "restart", "items_changed"}
)

declare_event(
    "export_finished",
    status=EnumField(FINAL | {"ready"}),
    failure=EnumField(FAILURES | {"none"}),
    images=IntField(0, 1_000_000),
)
declare_event("export_swept", removed=IntField(0, 1_000_000))


class ExportTooLargeRequestError(StorageError):
    """The estimated size is above the cap (refused before generation)."""


@dataclass
class _Live:
    user_key: str
    key: bytes | None = None
    path: Path | None = None
    token_hash: str | None = None
    link_expires: float | None = None


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class ExportManager:
    def __init__(
        self,
        db: AsyncDatabase,
        storage: SecureStorage,
        clock: Clock,
        *,
        max_images: int,
        max_bytes: int,
        directory: Path | None = None,
    ) -> None:
        self.db = db
        self.storage = storage
        self.clock = clock
        self.max_images = max_images
        self.max_bytes = max_bytes
        self.directory = directory or storage.data_dir / EXPORTS_DIRNAME
        self._live: dict[str, _Live] = {}
        self._tokens: dict[str, str] = {}  # token hash -> export ID
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._selections: dict[str, Selection] = {}
        # Seams for failure tests (crash during generation, disk full).
        self.package: Callable[..., bytes] = package
        self.write_file: Callable[[Path, bytes], None] = _write_file

    @property
    def conn(self) -> Any:
        return self.storage.conn

    # ------------------------------------------------------------------ startup

    async def start(self) -> None:
        """Keys do not survive a restart: delete every export file and close open rows."""
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.directory, 0o700)
        for entry in self.directory.iterdir():
            with contextlib.suppress(FileNotFoundError):
                entry.unlink()

        def close_rows() -> None:
            self.conn.execute(
                "UPDATE exports SET status = 'failed', failure = 'restart', file_id = NULL,"
                " downloads_left = 0, finished_at = COALESCE(finished_at, ?)"
                " WHERE status IN ('queued', 'building')",
                (self.clock.now(),),
            )
            self.conn.execute(
                "UPDATE exports SET status = 'expired', file_id = NULL, downloads_left = 0"
                " WHERE status = 'ready'"
            )
            self.conn.execute(
                "DELETE FROM export_items WHERE export_id IN (SELECT id FROM exports"
                " WHERE status NOT IN ('queued', 'building', 'ready'))"
            )

        await self.db.run(close_rows)

    async def stop(self) -> None:
        for task in list(self._tasks.values()):
            task.cancel()
        for task in list(self._tasks.values()):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        for export_id in list(self._live):
            self._discard(export_id)

    # ------------------------------------------------------------------ requests

    async def create(self, user_key: str, spec: ExportSpec) -> str:
        now = self.clock.now()
        export_id = secrets.token_hex(16)

        def work() -> list[str]:
            active = self.conn.execute(
                "SELECT 1 FROM exports WHERE user_key = ? AND status IN"
                " ('queued', 'building', 'ready')",
                (user_key,),
            ).fetchone()
            if active:
                raise ConflictError("export in progress")
            vault = self.storage.vault
            selection = resolve(vault, user_key, spec, max_images=self.max_images)
            if estimated_image_bytes(vault, user_key, selection, spec.parts) > self.max_bytes:
                raise ExportTooLargeRequestError("export too large")
            self.conn.execute(
                "INSERT INTO exports (id, user_key, created_at, filters_json, parts, status,"
                " item_count, size, file_id, expires_at, downloads_left, full_numbers)"
                " VALUES (?, ?, ?, ?, ?, 'queued', ?, 0, NULL, ?, 1, ?)",
                (export_id, user_key, now, json.dumps(spec.describe(), sort_keys=True),
                 parts_mask(spec.parts), len(selection.image_ids), now + MAX_AGE_SECONDS,
                 int(spec.full_numbers)),
            )  # fmt: skip
            self.conn.executemany(
                "INSERT INTO export_items (export_id, user_key, image_id) VALUES (?, ?, ?)",
                [(export_id, user_key, i) for i in selection.image_ids],
            )
            self._live[export_id] = _Live(user_key)
            self._selections[export_id] = selection
            return selection.image_ids

        await self.db.run(work)
        self._tasks[export_id] = asyncio.create_task(self._build(export_id, user_key, spec))
        return export_id

    async def _set(self, export_id: str, **values: object) -> None:
        cols = ", ".join(f"{k} = ?" for k in values)

        def work() -> None:
            self.conn.execute(f"UPDATE exports SET {cols} WHERE id = ?",  # noqa: S608 - fixed column names
                              (*values.values(), export_id))  # fmt: skip

        await self.db.run(work)

    async def _build(self, export_id: str, user_key: str, spec: ExportSpec) -> None:
        live = self._live[export_id]
        selection = self._selections.pop(export_id)
        tmp: Path | None = None
        failure = "internal"
        try:
            await self._set(export_id, status="building")
            vault = self.storage.vault
            data = await self.db.run(
                collect, vault, user_key, selection, parts=spec.parts,
                full_numbers=spec.full_numbers, exported_at=self.clock.now(),
            )  # fmt: skip
            images: dict[str, bytes] = {}
            for image_id, kind, zip_path in data.images:
                images[zip_path] = await self.db.run(vault.read_blob, user_key, image_id, kind)
            manifest = {"selection": spec.describe(), "parts": list(spec.parts)}
            zipped = await asyncio.to_thread(
                self.package, data, images, manifest_extra=manifest, max_bytes=self.max_bytes
            )
            del images
            key = aead.new_key()
            sealed = aead.seal(key, zipped, aead.aad("export", export_id, user_key))
            del zipped
            name = secrets.token_hex(16)
            path = self.directory / name
            tmp = self.directory / f".{name}.part"
            await asyncio.to_thread(self.write_file, tmp, sealed)
            os.replace(tmp, path)
            tmp = None
            live.key, live.path = key, path
            await self._set(export_id, status="ready", size=len(sealed), file_id=name,
                            item_count=data.counts["images"])  # fmt: skip
            log_event(logger, logging.INFO, "export_finished", status="ready", failure="none",
                      images=data.counts["images"])  # fmt: skip
            return
        except asyncio.CancelledError:
            self._cleanup_partial(tmp)
            self._discard(export_id)
            raise
        except ExportTooLargeError:
            failure = "too_large"
        except OSError as exc:
            failure = "disk_full" if exc.errno in (errno.ENOSPC, errno.EDQUOT) else "storage"
        except StorageError:
            failure = "storage"
        except Exception:  # any other crash: the partial file goes, the row says failed
            failure = "internal"
        finally:
            self._tasks.pop(export_id, None)
        self._cleanup_partial(tmp)
        self._discard(export_id)
        with contextlib.suppress(Exception):
            await self._finish(export_id, "failed", failure)

    @staticmethod
    def _cleanup_partial(tmp: Path | None) -> None:
        if tmp is not None:
            with contextlib.suppress(FileNotFoundError):
                tmp.unlink()

    def _discard(self, export_id: str) -> None:
        """Forget the key and token and delete the file (idempotent)."""
        live = self._live.pop(export_id, None)
        if live is None:
            return
        if live.token_hash is not None:
            self._tokens.pop(live.token_hash, None)
        live.key = None
        if live.path is not None:
            with contextlib.suppress(FileNotFoundError):
                live.path.unlink()

    async def _finish(self, export_id: str, status: str, failure: str | None = None) -> None:
        self._discard(export_id)

        def work() -> None:
            self.conn.execute(
                "UPDATE exports SET status = ?, failure = ?, file_id = NULL, downloads_left = 0,"
                " finished_at = ? WHERE id = ? AND status IN ('queued', 'building', 'ready')",
                (status, failure, self.clock.now(), export_id),
            )
            self.conn.execute("DELETE FROM export_items WHERE export_id = ?", (export_id,))

        await self.db.run(work)
        if status != "downloaded":
            log_event(logger, logging.INFO, "export_finished", status=status,
                      failure=failure or "none", images=0)  # fmt: skip

    # ------------------------------------------------------------------ owner actions

    def _owned(self, user_key: str, export_id: str) -> Any:
        row = self.conn.execute(
            "SELECT id, created_at, filters_json, parts, status, item_count, size, expires_at,"
            " finished_at, failure, full_numbers, link_expires_at FROM exports"
            " WHERE id = ? AND user_key = ?",
            (export_id, user_key),
        ).fetchone()
        if row is None:
            raise NotFoundError("export not found")
        return row

    async def detail(self, user_key: str, export_id: str) -> dict[str, Any]:
        return _row_json(await self.db.run(self._owned, user_key, export_id))

    async def history(self, user_key: str) -> list[dict[str, Any]]:
        rows = await self.db.run(
            lambda: self.conn.execute(
                "SELECT id, created_at, filters_json, parts, status, item_count, size,"
                " expires_at, finished_at, failure, full_numbers, link_expires_at FROM exports"
                " WHERE user_key = ? ORDER BY created_at DESC LIMIT 50",
                (user_key,),
            ).fetchall()
        )
        return [_row_json(r) for r in rows]

    async def cancel(self, user_key: str, export_id: str) -> None:
        row = await self.db.run(self._owned, user_key, export_id)
        if row[4] not in ACTIVE:
            raise ConflictError("export not active")
        task = self._tasks.pop(export_id, None)
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await self._finish(export_id, "cancelled")

    async def issue_link(self, user_key: str, export_id: str) -> tuple[str, float]:
        """The single-use download token (shown once) and its expiry."""
        row = await self.db.run(self._owned, user_key, export_id)
        live = self._live.get(export_id)
        if row[4] != "ready" or live is None or live.path is None:
            raise ConflictError("export not ready")
        if live.token_hash is not None:
            raise ConflictError("link already issued")
        if not await self._items_intact(export_id, user_key):
            await self._finish(export_id, "removed", "items_changed")
            raise ConflictError("export removed")
        token = secrets.token_urlsafe(32)
        expires = min(self.clock.now() + LINK_SECONDS, float(row[7]))
        live.token_hash, live.link_expires = _token_hash(token), expires
        self._tokens[live.token_hash] = export_id
        await self._set(export_id, link_expires_at=expires)
        return token, expires

    async def download(self, token: str) -> bytes:
        """Single use: the token is consumed before anything else, then the file is read,
        decrypted and deleted with its key. Raises NotFoundError for an unknown, used or
        expired token and for an export whose items or account changed."""
        export_id = self._tokens.pop(_token_hash(token), None)
        live = self._live.get(export_id) if export_id else None
        if export_id is None or live is None or live.key is None or live.path is None:
            raise NotFoundError("no such link")
        live.token_hash = None
        if live.link_expires is None or self.clock.now() >= live.link_expires:
            await self._finish(export_id, "expired")
            raise NotFoundError("link expired")
        if not await self._items_intact(export_id, live.user_key):
            await self._finish(export_id, "removed", "items_changed")
            raise NotFoundError("export removed")
        key, path = live.key, live.path
        try:
            sealed = await asyncio.to_thread(path.read_bytes)
            data = aead.open_sealed(key, sealed, aead.aad("export", export_id, live.user_key))
        except (OSError, aead.CryptoError):
            await self._finish(export_id, "failed", "storage")
            raise NotFoundError("export unreadable") from None
        await self._finish(export_id, "downloaded")
        log_event(logger, logging.INFO, "export_finished", status="downloaded",
                  failure="none", images=0)  # fmt: skip
        return data

    async def _items_intact(self, export_id: str, user_key: str) -> bool:
        def work() -> bool:
            user = self.conn.execute(
                "SELECT deletion_state FROM users WHERE user_key = ?", (user_key,)
            ).fetchone()
            if user is None or user[0] != "active":
                return False
            gone = self.conn.execute(
                "SELECT 1 FROM export_items e LEFT JOIN images i ON i.id = e.image_id"
                " AND i.user_key = e.user_key WHERE e.export_id = ?"
                " AND (i.id IS NULL OR i.deleted_at IS NOT NULL) LIMIT 1",
                (export_id,),
            ).fetchone()
            row = self.conn.execute(
                "SELECT 1 FROM exports WHERE id = ? AND user_key = ?", (export_id, user_key)
            ).fetchone()
            return gone is None and row is not None

        return bool(await self.db.run(work))

    async def drop_user(self, user_key: str) -> None:
        """Delete-all: every export of the user goes now (rows go with the account)."""
        for export_id, live in list(self._live.items()):
            if live.user_key == user_key:
                task = self._tasks.pop(export_id, None)
                if task is not None:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await task
                await self._finish(export_id, "cancelled")

    async def reconcile(self, user_key: str) -> None:
        """After a deletion through the API: exports containing a deleted image go now."""
        for export_id, live in list(self._live.items()):
            if (
                live.user_key == user_key
                and export_id not in self._tasks
                and not (await self._items_intact(export_id, user_key))
            ):
                await self._finish(export_id, "removed", "items_changed")

    async def join(self) -> None:
        """Wait until no export is being built (tests and shutdown)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks.values()), return_exceptions=True)

    # ------------------------------------------------------------------ sweeper

    async def sweep(self) -> int:
        """Remove exports past their link expiry or one-hour limit, those whose items or
        account changed, and any file in the directory that no live export owns."""
        now = self.clock.now()
        removed = 0
        for export_id, live in list(self._live.items()):
            if export_id in self._tasks:
                continue  # still building
            row = await self.db.run(
                lambda e=export_id: self.conn.execute(
                    "SELECT expires_at, status FROM exports WHERE id = ?", (e,)
                ).fetchone()
            )
            if row is None or row[1] not in ACTIVE:
                self._discard(export_id)
                removed += 1
            elif now >= float(row[0]) or (live.link_expires is not None
                                          and now >= live.link_expires):  # fmt: skip
                await self._finish(export_id, "expired")
                removed += 1
            elif not await self._items_intact(export_id, live.user_key):
                await self._finish(export_id, "removed", "items_changed")
                removed += 1
        owned = {live.path.name for live in self._live.values() if live.path is not None}
        building = bool(self._tasks)
        if self.directory.exists():
            for entry in self.directory.iterdir():
                if entry.name in owned or (building and entry.name.endswith(".part")):
                    continue
                with contextlib.suppress(FileNotFoundError):
                    entry.unlink()
                    removed += 1
        if removed:
            log_event(logger, logging.INFO, "export_swept", removed=removed)
        return removed


def _write_file(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)


def _iso(ts: object) -> str | None:
    return iso(None if ts is None else float(ts))  # type: ignore[arg-type]


def _row_json(row: Any) -> dict[str, Any]:
    return {
        "id": row[0],
        "created_at": _iso(row[1]),
        "selection": json.loads(row[2]),
        "parts": parts_of(int(row[3])),
        "status": row[4],
        "images": row[5],
        "size": row[6],
        "expires_at": _iso(row[7]),
        "finished_at": _iso(row[8]),
        "failure": row[9],
        "full_numbers": bool(row[10]),
        "link_expires_at": _iso(row[11]),
    }
