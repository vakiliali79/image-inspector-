"""Phase 2 stub pipeline: decode and sanitise the image, return basic metadata.

It proves the end-to-end flow (download → worker → result → reply), deadlines, crash
handling and cleanup, without any analysis. **No OCR, quality analysis,
classification or report generation**: those are Phases 3-6. Pillow is imported at
module import, which the worker does before it reports ``READY`` (standing in for
model loading in later phases).
"""

import time
from pathlib import Path

import PIL.Image  # noqa: F401 - loaded before READY, like models in later phases

from image_inspector.errors import ErrorCode, ImageRejectedError
from image_inspector.security.validation import decode_and_sanitize
from image_inspector.workers.protocol import Error, ImageMetadata, Result, WorkerMessage


def run(input_path: Path, job_id: str, limits: dict[str, int]) -> WorkerMessage:
    started = time.monotonic()
    try:
        image = decode_and_sanitize(
            input_path, max_pixels=limits["max_pixels"], min_side=limits["min_side"]
        )
    except ImageRejectedError as exc:
        return Error(job_id, exc.code)
    except Exception:
        return Error(job_id, ErrorCode.INTERNAL)
    return Result(
        job_id,
        ImageMetadata(
            format=image.format,
            width=image.width,
            height=image.height,
            original_width=image.original_width,
            original_height=image.original_height,
            exif_orientation=image.exif_orientation,
            had_metadata=image.had_metadata,
            frame_count=image.frame_count,
            decode_ms=int((time.monotonic() - started) * 1000),
        ),
    )
