"""Worker pipeline: decode, sanitise and prepare the image for the DeepSeek vision API.

Runs in the isolated worker process (ARCHITECTURE §11), never in the bot process:

1. decode and sanitise exactly as before (``security/validation.py``: format sniffing,
   pixel and side limits, EXIF orientation applied, all metadata dropped);
2. keep the original resolution unless the longest side exceeds ``max_side`` (DeepSeek
   accepts up to 8192 px per side), in which case it is scaled down proportionally;
3. encode as a baseline JPEG without metadata and write it as ``PREPARED_NAME`` into the
   job directory (mode 0600, never overwriting, never following a symlink). If the file
   would exceed ``MAX_PREPARED_BYTES``, the quality is lowered step by step; the image
   is never cropped;
4. write a small metadata-free JPEG thumbnail as ``THUMB_NAME`` (stored encrypted with
   the image from P7, Plan §7.1).

There is no OCR and no image-content analysis here: the image is only prepared for
transport. Options are JSON primitives built by the bot (``Settings.prep_options``).
Nothing here logs.
"""

import io
import os
from pathlib import Path
from typing import Final

from PIL import Image

from image_inspector.errors import ErrorCode
from image_inspector.pipeline.stub import decode
from image_inspector.workers.protocol import (
    MAX_PREPARED_BYTES,
    MAX_THUMB_BYTES,
    PREPARED_NAME,
    THUMB_NAME,
    Error,
    Result,
    WorkerMessage,
)

_DEFAULTS: Final[dict[str, int]] = {"max_side": 4096, "jpeg_quality": 92}
_RANGES: Final[dict[str, tuple[int, int]]] = {"max_side": (1024, 8192), "jpeg_quality": (60, 95)}
_MIN_QUALITY: Final[int] = 60
# Thumbnail stored with the image (Plan §7.1): metadata-stripped, small, made here in the
# isolated worker from the already sanitised image.
THUMB_MAX_SIDE: Final[int] = 320
THUMB_QUALITY: Final[int] = 80
_options: dict[str, int] = dict(_DEFAULTS)


def load(options: dict[str, object]) -> None:
    """Validate the options once, before READY; unknown keys or bad values raise."""
    parsed = dict(_DEFAULTS)
    for key, value in options.items():
        if key not in _RANGES or type(value) is not int:
            raise ValueError("invalid preparation option")
        low, high = _RANGES[key]
        if not low <= value <= high:
            raise ValueError("invalid preparation option")
        parsed[key] = value
    _options.clear()
    _options.update(parsed)


def fit(image: Image.Image, max_side: int) -> Image.Image:
    """The image itself when its longest side is within ``max_side``, else a scaled copy."""
    longest = max(image.width, image.height)
    if longest <= max_side:
        return image
    scale = max_side / longest
    size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    return image.resize(size, Image.Resampling.LANCZOS)


def encode_jpeg(image: Image.Image, quality: int) -> bytes:
    """Baseline JPEG of at most ``MAX_PREPARED_BYTES``; lower quality until it fits."""
    current = quality
    while True:
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=current, optimize=True, subsampling=0)
        data = buffer.getvalue()
        if len(data) <= MAX_PREPARED_BYTES or current <= _MIN_QUALITY:
            break
        current = max(_MIN_QUALITY, current - 10)
    if len(data) > MAX_PREPARED_BYTES:
        raise ValueError("prepared image too large")
    return data


def make_thumbnail(image: Image.Image) -> bytes:
    thumb = image.copy()
    try:
        thumb.thumbnail((THUMB_MAX_SIDE, THUMB_MAX_SIDE), Image.Resampling.LANCZOS)
        if thumb.mode not in ("RGB", "L"):
            converted = thumb.convert("RGB")
            thumb.close()
            thumb = converted
        buffer = io.BytesIO()
        thumb.save(buffer, format="JPEG", quality=THUMB_QUALITY, optimize=True)
    finally:
        thumb.close()
    data = buffer.getvalue()
    if len(data) > MAX_THUMB_BYTES:
        raise ValueError("thumbnail too large")
    return data


def _write_new(path: Path, data: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)


def run(input_path: Path, job_id: str, limits: dict[str, int]) -> WorkerMessage:
    decoded = decode(input_path, job_id, limits)
    if isinstance(decoded, Error):
        return decoded
    sanitized, metadata = decoded
    try:
        prepared = fit(sanitized.image, _options["max_side"])
        try:
            data = encode_jpeg(prepared, _options["jpeg_quality"])
        finally:
            if prepared is not sanitized.image:
                prepared.close()
        _write_new(input_path.parent / PREPARED_NAME, data)
        thumb = make_thumbnail(sanitized.image)
        _write_new(input_path.parent / THUMB_NAME, thumb)
    except ValueError:
        return Error(job_id, ErrorCode.IMAGE_TOO_LARGE)
    except Exception:
        return Error(job_id, ErrorCode.INTERNAL)
    finally:
        sanitized.image.close()
    return Result(job_id, metadata, len(data), len(thumb))
