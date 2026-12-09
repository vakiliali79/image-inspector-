"""Image validation and sanitisation (security/validation.py)."""

from pathlib import Path

import pytest
from PIL import Image

from image_inspector.errors import ErrorCode, ImageRejectedError
from image_inspector.security.validation import decode_and_sanitize, sniff_file, sniff_format
from tests.support import images

LIMITS = {"max_pixels": 40_000_000, "min_side": 32}


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP", "BMP", "TIFF"])
def test_allowed_formats_decode(tmp_path: Path, fmt: str) -> None:
    path = images.write(tmp_path / "in.bin", images.make_image(fmt, (64, 48)))
    assert sniff_file(path) == fmt
    result = decode_and_sanitize(path, **LIMITS)
    assert result.format == fmt
    assert (result.width, result.height) == (64, 48)
    assert result.image.mode == "RGB"
    assert result.frame_count == 1


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"hello world, this is text",
        b"%PDF-1.7\n",
        b"GIF89a" + b"\x00" * 20,
        b"PK\x03\x04" + b"\x00" * 20,
        b"<svg xmlns='http://www.w3.org/2000/svg'/>",
        b"\x00\x00\x00\x18ftypheic",
    ],
)
def test_non_allowed_content_is_rejected_by_magic_bytes(tmp_path: Path, data: bytes) -> None:
    path = images.write(tmp_path / "in.bin", data)
    assert sniff_format(data[:16]) is None
    with pytest.raises(ImageRejectedError) as info:
        decode_and_sanitize(path, **LIMITS)
    assert info.value.code is ErrorCode.UNSUPPORTED_FORMAT


def test_gif_is_rejected_even_though_pillow_can_read_it(tmp_path: Path) -> None:
    path = images.write(tmp_path / "in.bin", images.make_animated_gif())
    with pytest.raises(ImageRejectedError) as info:
        decode_and_sanitize(path, **LIMITS)
    assert info.value.code is ErrorCode.UNSUPPORTED_FORMAT


def test_extension_and_name_are_irrelevant(tmp_path: Path) -> None:
    # A PNG saved as "photo.jpg" is identified by content, not by name.
    path = images.write(tmp_path / "photo.jpg", images.make_image("PNG"))
    assert decode_and_sanitize(path, **LIMITS).format == "PNG"


def test_exif_and_gps_are_stripped_and_orientation_applied(tmp_path: Path) -> None:
    path = images.write(tmp_path / "in.bin", images.make_jpeg_with_exif((80, 40), 6))
    with Image.open(path) as original:
        assert original.getexif().get_ifd(images.GPS_IFD)  # the fixture really has GPS
    result = decode_and_sanitize(path, **LIMITS)
    assert result.had_metadata is True
    assert result.exif_orientation == 6
    assert (result.original_width, result.original_height) == (80, 40)
    assert (result.width, result.height) == (40, 80)  # rotated by exif_transpose
    assert not result.image.getexif()
    assert result.image.info == {}
    saved = tmp_path / "out.png"
    result.image.save(saved)
    with Image.open(saved) as reopened:
        assert not reopened.getexif()
        assert "exif" not in reopened.info
        assert "icc_profile" not in reopened.info


def test_alpha_is_flattened(tmp_path: Path) -> None:
    path = images.write(tmp_path / "in.bin", images.make_rgba_png())
    result = decode_and_sanitize(path, **LIMITS)
    assert result.image.mode == "RGB"
    assert result.image.getpixel((0, 0)) == (255, 255, 255)


def test_multiframe_uses_first_frame(tmp_path: Path) -> None:
    path = images.write(tmp_path / "in.bin", images.make_multiframe_tiff())
    result = decode_and_sanitize(path, **LIMITS)
    assert result.frame_count == 3
    assert result.image.getpixel((0, 0)) == (0, 0, 0)


def test_too_many_pixels_rejected_before_decode(tmp_path: Path) -> None:
    data = images.make_bomb_png(8000)  # 64 megapixels declared
    assert len(data) < 100_000
    path = images.write(tmp_path / "in.bin", data)
    with pytest.raises(ImageRejectedError) as info:
        decode_and_sanitize(path, max_pixels=40_000_000, min_side=32)
    assert info.value.code is ErrorCode.IMAGE_TOO_LARGE


def test_too_small_rejected(tmp_path: Path) -> None:
    path = images.write(tmp_path / "in.bin", images.make_image("PNG", (20, 400)))
    with pytest.raises(ImageRejectedError) as info:
        decode_and_sanitize(path, **LIMITS)
    assert info.value.code is ErrorCode.IMAGE_TOO_SMALL


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
def test_truncated_image_is_corrupt(tmp_path: Path, fmt: str) -> None:
    data = images.make_image(fmt, (200, 200))
    path = images.write(tmp_path / "in.bin", data[: len(data) // 2])
    with pytest.raises(ImageRejectedError) as info:
        decode_and_sanitize(path, **LIMITS)
    assert info.value.code is ErrorCode.IMAGE_CORRUPT


def test_garbage_after_valid_magic_is_corrupt(tmp_path: Path) -> None:
    path = images.write(tmp_path / "in.bin", b"\x89PNG\r\n\x1a\n" + b"\xde\xad" * 100)
    with pytest.raises(ImageRejectedError) as info:
        decode_and_sanitize(path, **LIMITS)
    assert info.value.code is ErrorCode.IMAGE_CORRUPT


def test_rejection_message_is_fixed(tmp_path: Path) -> None:
    secret_name = tmp_path / "secret-invoice-name.bin"
    images.write(secret_name, b"not an image at all")
    with pytest.raises(ImageRejectedError) as info:
        decode_and_sanitize(secret_name, **LIMITS)
    text = str(info.value) + repr(info.value)
    assert "secret-invoice-name" not in text
    assert "not an image" not in text
