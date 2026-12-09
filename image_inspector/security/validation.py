"""Image intake validation and sanitisation.

Two layers, both based on *content*, never on file names or the MIME type Telegram
reports (FR-IN-02):

* :func:`sniff_format` reads the first bytes (magic numbers). It is cheap and runs in
  the bot process right after download, before a job is dispatched.
* :func:`decode_and_sanitize` runs **inside a worker process** (ARCHITECTURE §3, stage
  2), so a crash in a native decoder cannot take down the bot. It enforces the format
  allow-list, the pixel limit (decompression-bomb guard) *before* decoding pixel data,
  the minimum size, takes the first frame only, applies the EXIF orientation, and
  returns a fresh RGB image that carries **no metadata** (EXIF, GPS, ICC, XMP, text
  chunks).

Pillow is imported lazily, so the bot process (which only sniffs) does not load it.
Errors are reported as :class:`~image_inspector.errors.ImageRejectedError` with an
:class:`~image_inspector.errors.ErrorCode`; the exception message is fixed and never
contains file content or paths.
"""

import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal

from image_inspector.errors import ErrorCode, ImageRejectedError

if TYPE_CHECKING:
    from PIL import Image

    from image_inspector.quality.jpeg import JpegQuality

ImageFormat = Literal["JPEG", "PNG", "WEBP", "BMP", "TIFF"]
ALLOWED_FORMATS: Final[frozenset[str]] = frozenset({"JPEG", "PNG", "WEBP", "BMP", "TIFF"})
SNIFF_BYTES: Final[int] = 16

# EXIF tag numbers.
_EXIF_ORIENTATION: Final[int] = 0x0112


def sniff_format(header: bytes) -> ImageFormat | None:
    """Identify an allowed image format from its leading bytes, or return ``None``."""
    if header.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "WEBP"
    if header.startswith(b"BM") and len(header) >= 14:
        return "BMP"
    if header.startswith((b"II*\x00", b"MM\x00*")):
        return "TIFF"
    return None


def sniff_file(path: Path) -> ImageFormat | None:
    with path.open("rb") as handle:
        return sniff_format(handle.read(SNIFF_BYTES))


@dataclass(frozen=True, slots=True)
class SanitizedImage:
    """A decoded, orientation-corrected, metadata-free RGB image plus safe facts about it."""

    image: "Image.Image"
    format: ImageFormat
    original_width: int
    original_height: int
    width: int
    height: int
    exif_orientation: int  # 1 (none) .. 8; 0 when absent
    had_metadata: bool
    frame_count: int
    # Estimated IJG quality of a JPEG's luminance table (Phase 4); None for other formats.
    jpeg: "JpegQuality | None" = None


def decode_and_sanitize(path: Path, *, max_pixels: int, min_side: int) -> SanitizedImage:
    """Decode the first frame of `path` safely and return a sanitised copy.

    Raises :class:`ImageRejectedError` with ``E_UNSUPPORTED_FORMAT``, ``E_IMAGE_TOO_LARGE``,
    ``E_IMAGE_TOO_SMALL`` or ``E_IMAGE_CORRUPT``.
    """
    from PIL import Image, ImageOps, UnidentifiedImageError

    # Pillow's own bomb guard as a second line: warn at max_pixels, error at 2x.
    # Warnings are turned into errors so that no oversized image is ever decoded.
    Image.MAX_IMAGE_PIXELS = max_pixels
    if sniff_file(path) is None:
        raise ImageRejectedError(ErrorCode.UNSUPPORTED_FORMAT)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path, formats=sorted(ALLOWED_FORMATS)) as opened:
                fmt = opened.format
                if fmt not in ALLOWED_FORMATS:
                    raise ImageRejectedError(ErrorCode.UNSUPPORTED_FORMAT)
                width, height = opened.size
                # Checked from the header, before any pixel data is decoded.
                if width * height > max_pixels:
                    raise ImageRejectedError(ErrorCode.IMAGE_TOO_LARGE)
                if min(width, height) < min_side:
                    raise ImageRejectedError(ErrorCode.IMAGE_TOO_SMALL)
                frame_count = int(getattr(opened, "n_frames", 1))
                opened.seek(0)
                exif = opened.getexif()
                orientation = int(exif.get(_EXIF_ORIENTATION, 0) or 0)
                had_metadata = bool(exif) or bool(opened.info)
                jpeg = _jpeg_quality(opened) if fmt == "JPEG" else None
                opened.load()
                oriented = ImageOps.exif_transpose(opened)
                rgb = _to_rgb(oriented)
    except ImageRejectedError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ImageRejectedError(ErrorCode.IMAGE_TOO_LARGE) from None
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, EOFError):
        raise ImageRejectedError(ErrorCode.IMAGE_CORRUPT) from None
    # A brand-new image holds pixels only: no info dict, no EXIF, no ICC profile.
    clean = Image.new("RGB", rgb.size)
    clean.paste(rgb)
    return SanitizedImage(
        image=clean,
        format=fmt,  # type: ignore[arg-type]  # checked against ALLOWED_FORMATS above
        original_width=width,
        original_height=height,
        width=clean.width,
        height=clean.height,
        exif_orientation=orientation if 1 <= orientation <= 8 else 0,
        had_metadata=had_metadata,
        frame_count=frame_count,
        jpeg=jpeg,
    )


def _jpeg_quality(opened: "Image.Image") -> "JpegQuality | None":
    """Quality estimate from the quantisation tables; only numbers leave the file."""
    from image_inspector.quality.jpeg import estimate

    tables = getattr(opened, "quantization", None)
    if not isinstance(tables, dict):
        return None
    return estimate(tables)


def _to_rgb(image: "Image.Image") -> "Image.Image":
    from PIL import Image

    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return image.convert("RGB")
