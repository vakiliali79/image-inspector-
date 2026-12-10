"""Adversarial image corpus (P14): mutated, truncated, spliced and declared-huge inputs.

Validation runs in the isolated worker in production; here the function is called
directly. Every input must end in one of two outcomes: a sanitised RGB image within the
limits, or ``ImageRejectedError`` with a fixed code. Any other exception, a mode other
than RGB or a size outside the limits is a defect.
"""

import struct
import zlib
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from image_inspector.errors import ImageRejectedError
from image_inspector.security.validation import decode_and_sanitize
from tests.support import images

LIMITS = {"max_pixels": 4_000_000, "min_side": 32}
FORMATS = ("JPEG", "PNG", "WEBP", "BMP", "TIFF")
SEEDS = {fmt: images.make_image(fmt, (64, 48)) for fmt in FORMATS}


def _check(tmp: Path, data: bytes) -> None:
    path = tmp / "in.bin"
    path.write_bytes(data)
    try:
        result = decode_and_sanitize(path, **LIMITS)
    except ImageRejectedError:
        return
    assert result.image.mode == "RGB"
    assert result.width >= LIMITS["min_side"]
    assert result.height >= LIMITS["min_side"]
    assert result.width * result.height <= LIMITS["max_pixels"]


@settings(
    max_examples=150, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(
    fmt=st.sampled_from(FORMATS),
    flips=st.lists(st.tuples(st.integers(0, 10_000), st.integers(0, 255)), min_size=1, max_size=12),
)
def test_byte_flips(tmp_path: Path, fmt: str, flips: list[tuple[int, int]]) -> None:
    data = bytearray(SEEDS[fmt])
    for pos, value in flips:
        data[pos % len(data)] = value
    _check(tmp_path, bytes(data))


@settings(
    max_examples=100, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(fmt=st.sampled_from(FORMATS), cut=st.integers(0, 100_000), tail=st.binary(max_size=64))
def test_truncation_and_trailing_garbage(tmp_path: Path, fmt: str, cut: int, tail: bytes) -> None:
    seed = SEEDS[fmt]
    _check(tmp_path, seed[: cut % (len(seed) + 1)] + tail)


@settings(
    max_examples=100, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(data=st.binary(max_size=4096))
def test_random_bytes(tmp_path: Path, data: bytes) -> None:
    _check(tmp_path, data)


def _png_with_size(width: int, height: int) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF))  # fmt: skip

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00" * 16)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


@pytest.mark.parametrize(("width", "height"), [(100_000, 100_000), (2**31 - 1, 1),
                                                (1, 2**31 - 1), (65_535, 65_535)])  # fmt: skip
def test_declared_huge_dimensions_are_rejected_without_decoding(
    tmp_path: Path, width: int, height: int
) -> None:
    path = tmp_path / "in.bin"
    path.write_bytes(_png_with_size(width, height))
    with pytest.raises(ImageRejectedError):
        decode_and_sanitize(path, **LIMITS)


def test_polyglot_png_with_appended_zip_is_sanitised(tmp_path: Path) -> None:
    data = SEEDS["PNG"] + b"PK\x03\x04" + b"\x00" * 64
    path = tmp_path / "in.bin"
    path.write_bytes(data)
    try:
        result = decode_and_sanitize(path, **LIMITS)
    except ImageRejectedError:
        return
    assert result.image.mode == "RGB"  # only the decoded pixels go further


@pytest.mark.parametrize(("offset", "value"), [(26, 2), (8, 0)])
def test_pillow_warnings_on_damaged_tiff_do_not_escape(
    tmp_path: Path, offset: int, value: int
) -> None:
    """Regression (F-10): Hypothesis found TIFFs whose damaged tags make Pillow warn
    ("tag 257 had too many entries", "Corrupt EXIF data"). The warning must not leave
    the decoder: the test runs with warnings as errors, so an escaping warning fails."""
    data = bytearray(SEEDS["TIFF"])
    data[offset] = value
    _check(tmp_path, bytes(data))
    _check(tmp_path, SEEDS["TIFF"][:8])


def test_damaged_tiff_type_error_is_rejected(tmp_path: Path) -> None:
    """Regression: Hypothesis found a TIFF whose damaged tag makes Pillow raise TypeError
    ("Missing dimensions"); it must end as a declared rejection, not an internal error."""
    data = bytearray(SEEDS["TIFF"])
    data[130] = 1
    _check(tmp_path, bytes(data))
