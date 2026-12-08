"""Safe download of a Telegram file into a job directory (FR-IN-03, FR-IN-06).

* The size Telegram reports is checked *before* downloading (by the caller and again
  after ``getFile``); the download itself is capped as well, because ``file_size`` may
  be missing or wrong.
* The file is written to ``<job_dir>/in.bin`` (server-chosen name; the user's file name
  is never used) through ``TempStorage.open_new_file`` (``O_EXCL | O_NOFOLLOW``, 0600).
* The download URL contains the bot token. It is never logged, and exceptions raised
  here carry fixed messages only.
* The content type is decided by magic bytes after download (``sniff_file``); the MIME
  type and the file name Telegram reports are only a pre-filter.
"""

import asyncio
from pathlib import Path
from typing import Final

from aiogram import Bot

from image_inspector.errors import ErrorCode, ImageRejectedError
from image_inspector.security.tempfiles import TempStorage
from image_inspector.security.validation import ImageFormat, sniff_file

INPUT_NAME: Final[str] = "in.bin"
CHUNK_SIZE: Final[int] = 64 * 1024

# MIME types that are images but certainly unsupported (pre-filter only).
UNSUPPORTED_IMAGE_MIME: Final[frozenset[str]] = frozenset(
    {"image/gif", "image/svg+xml", "image/heic", "image/heif", "image/x-icon", "image/avif"}
)


def precheck(*, file_size: int | None, mime_type: str | None, max_bytes: int) -> None:
    """Reject before any download. ``mime_type`` is ``None`` for Telegram photos."""
    if mime_type is not None:
        mime = mime_type.lower()
        if not mime.startswith("image/"):
            raise ImageRejectedError(ErrorCode.NOT_AN_IMAGE)
        if mime in UNSUPPORTED_IMAGE_MIME:
            raise ImageRejectedError(ErrorCode.UNSUPPORTED_FORMAT)
    if file_size is not None and file_size > max_bytes:
        raise ImageRejectedError(ErrorCode.FILE_TOO_LARGE)


async def download_to_job(
    bot: Bot,
    *,
    file_id: str,
    storage: TempStorage,
    job_dir: Path,
    max_bytes: int,
    timeout: float,
) -> ImageFormat:
    """Download `file_id` into ``job_dir/in.bin`` and return the sniffed format.

    Raises :class:`ImageRejectedError` (``E_FILE_TOO_LARGE``, ``E_DOWNLOAD_FAILED``,
    ``E_UNSUPPORTED_FORMAT``). The caller owns `job_dir` and removes it on failure.
    """
    if bot.session.api.is_local:
        raise ImageRejectedError(ErrorCode.DOWNLOAD_FAILED)  # local Bot API not supported
    try:
        async with asyncio.timeout(timeout):
            tg_file = await bot.get_file(file_id)
            if tg_file.file_size is not None and tg_file.file_size > max_bytes:
                raise ImageRejectedError(ErrorCode.FILE_TOO_LARGE)
            if not tg_file.file_path:
                raise ImageRejectedError(ErrorCode.DOWNLOAD_FAILED)
            url = bot.session.api.file_url(bot.token, tg_file.file_path)
            written = 0
            with storage.open_new_file(job_dir, INPUT_NAME) as handle:
                stream = bot.session.stream_content(
                    url=url, timeout=int(timeout), chunk_size=CHUNK_SIZE, raise_for_status=True
                )
                try:
                    async for chunk in stream:
                        written += len(chunk)
                        if written > max_bytes:
                            raise ImageRejectedError(ErrorCode.FILE_TOO_LARGE)
                        handle.write(chunk)
                finally:
                    await stream.aclose()
    except ImageRejectedError:
        raise
    except asyncio.CancelledError:
        raise
    except Exception:  # network, Telegram API, timeout, disk: fixed code, no details
        raise ImageRejectedError(ErrorCode.DOWNLOAD_FAILED) from None
    if written == 0:
        raise ImageRejectedError(ErrorCode.NOT_AN_IMAGE)
    fmt = sniff_file(job_dir / INPUT_NAME)
    if fmt is None:
        raise ImageRejectedError(ErrorCode.UNSUPPORTED_FORMAT)
    return fmt
