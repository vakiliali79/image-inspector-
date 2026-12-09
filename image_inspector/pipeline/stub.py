"""Phase 2 stub pipeline: decode and sanitise the image, return basic metadata.

It proves the end-to-end flow (download → worker → result → reply), deadlines, crash
handling and cleanup, without any analysis. It remains the pipeline when OCR is
disabled (``OCR_ENABLED=false``) and in the supervisor tests. Pillow is imported at
module import, which the worker does before it reports ``READY``.
"""

import time
from pathlib import Path

import PIL.Image  # noqa: F401 - loaded before READY

from image_inspector.errors import ErrorCode, ImageRejectedError
from image_inspector.security.validation import SanitizedImage, decode_and_sanitize
from image_inspector.workers.protocol import Error, ImageMetadata, Result, WorkerMessage


def decode(
    input_path: Path, job_id: str, limits: dict[str, int]
) -> tuple[SanitizedImage, ImageMetadata] | Error:
    """Decode and sanitise; an :class:`Error` message on rejection or failure."""
    started = time.monotonic()
    try:
        image = decode_and_sanitize(
            input_path, max_pixels=limits["max_pixels"], min_side=limits["min_side"]
        )
    except ImageRejectedError as exc:
        return Error(job_id, exc.code)
    except Exception:
        return Error(job_id, ErrorCode.INTERNAL)
    metadata = ImageMetadata(
        format=image.format,
        width=image.width,
        height=image.height,
        original_width=image.original_width,
        original_height=image.original_height,
        exif_orientation=image.exif_orientation,
        had_metadata=image.had_metadata,
        frame_count=image.frame_count,
        decode_ms=int((time.monotonic() - started) * 1000),
    )
    return image, metadata


def run(input_path: Path, job_id: str, limits: dict[str, int]) -> WorkerMessage:
    decoded = decode(input_path, job_id, limits)
    if isinstance(decoded, Error):
        return decoded
    return Result(job_id, decoded[1])
