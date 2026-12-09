"""Generate test images with Pillow. No real user content is used anywhere in tests."""

import io
from pathlib import Path

from PIL import Image

GPS_IFD = 0x8825
ORIENTATION = 0x0112


def make_image(fmt: str = "PNG", size: tuple[int, int] = (64, 48), mode: str = "RGB") -> bytes:
    image = Image.new(mode, size, color=(10, 200, 30) if mode == "RGB" else 1)
    buffer = io.BytesIO()
    image.save(buffer, format=fmt)
    return buffer.getvalue()


def make_jpeg_with_exif(size: tuple[int, int] = (80, 40), orientation: int = 6) -> bytes:
    """A JPEG with an EXIF orientation tag and a GPS block (fake coordinates)."""
    image = Image.new("RGB", size, color=(120, 30, 30))
    exif = Image.Exif()
    exif[ORIENTATION] = orientation
    exif[0x010F] = "FakeCameraMaker"
    exif.get_ifd(GPS_IFD).update({1: "N", 2: (1.0, 2.0, 3.0), 3: "E", 4: (4.0, 5.0, 6.0)})
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", exif=exif.tobytes())
    return buffer.getvalue()


def make_rgba_png(size: tuple[int, int] = (40, 40)) -> bytes:
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def make_bomb_png(side: int = 8000) -> bytes:
    """A small file that declares a huge pixel count (mode "1" compresses very well)."""
    image = Image.new("1", (side, side), 0)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def make_animated_gif() -> bytes:
    frames = [Image.new("P", (40, 40), i) for i in range(3)]
    buffer = io.BytesIO()
    frames[0].save(buffer, format="GIF", save_all=True, append_images=frames[1:])
    return buffer.getvalue()


def make_multiframe_tiff() -> bytes:
    frames = [Image.new("RGB", (40, 40), (i * 50, 0, 0)) for i in range(3)]
    buffer = io.BytesIO()
    frames[0].save(buffer, format="TIFF", save_all=True, append_images=frames[1:])
    return buffer.getvalue()


def write(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path
