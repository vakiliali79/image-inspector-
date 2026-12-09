"""The Phase 3 worker pipeline (pipeline/ocr_pipeline.py) with a FAKE engine.

The real engine is exercised in test_ocr_engine_real.py and, end to end through real
worker processes, in test_main.py / test_bot.py when it is installed.
"""

from pathlib import Path

import pytest
from PIL import Image

from image_inspector.errors import ErrorCode, OcrUnavailableError
from image_inspector.ocr.result import OcrResult
from image_inspector.pipeline import ocr_pipeline
from image_inspector.workers.protocol import Error, Result
from tests.support import images
from tests.support.ocr import make_result

JOB = "0123456789abcdef0123456789abcdef"
LIMITS = {"max_pixels": 40_000_000, "min_side": 32}


class FakeEngine:
    def __init__(self, result: OcrResult | None = None, error: Exception | None = None) -> None:
        self.result = result or make_result([[("سلام", 0.95)]])
        self.error = error
        self.seen: list[tuple[str, tuple[int, int]]] = []

    def recognise(self, image: Image.Image) -> OcrResult:
        self.seen.append((image.mode, image.size))
        if self.error is not None:
            raise self.error
        return self.result


@pytest.fixture
def image_file(tmp_path: Path) -> Path:
    path = tmp_path / "in.bin"
    path.write_bytes(images.make_jpeg_with_exif((80, 40), 6))
    return path


def test_run_returns_metadata_and_ocr(monkeypatch: pytest.MonkeyPatch, image_file: Path) -> None:
    engine = FakeEngine()
    monkeypatch.setitem(ocr_pipeline._state, "engine", engine)
    msg = ocr_pipeline.run(image_file, JOB, LIMITS)
    assert isinstance(msg, Result)
    assert msg.ocr == engine.result
    assert (msg.metadata.width, msg.metadata.height) == (40, 80)  # EXIF-corrected
    assert engine.seen == [("RGB", (40, 80))]  # OCR sees the sanitised, upright image


def test_engine_failure_is_ocr_failed(monkeypatch: pytest.MonkeyPatch, image_file: Path) -> None:
    engine = FakeEngine(error=RuntimeError("secret text in message"))
    monkeypatch.setitem(ocr_pipeline._state, "engine", engine)
    assert ocr_pipeline.run(image_file, JOB, LIMITS) == Error(JOB, ErrorCode.OCR_FAILED)


def test_rejected_image_never_reaches_the_engine(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = FakeEngine()
    monkeypatch.setitem(ocr_pipeline._state, "engine", engine)
    path = tmp_path / "in.bin"
    path.write_bytes(images.make_image("PNG", (200, 200))[:300])
    assert ocr_pipeline.run(path, JOB, LIMITS) == Error(JOB, ErrorCode.IMAGE_CORRUPT)
    assert engine.seen == []


def test_run_without_load_is_an_internal_error(
    monkeypatch: pytest.MonkeyPatch, image_file: Path
) -> None:
    monkeypatch.setattr(ocr_pipeline, "_state", {})
    assert ocr_pipeline.run(image_file, JOB, LIMITS) == Error(JOB, ErrorCode.INTERNAL)


def test_load_fails_without_library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocr_pipeline, "_state", {})
    options: dict[str, object] = {
        "tesseract_lib": str(tmp_path / "missing.so"),
        "tessdata_dir": str(tmp_path),
    }
    with pytest.raises(OcrUnavailableError):
        ocr_pipeline.load(options)
    assert ocr_pipeline._state == {}
