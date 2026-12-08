"""Locate the real OCR engine (Tesseract library + models) for tests.

Tests that execute the real engine are marked ``requires_ocr_engine`` and are skipped,
with a reason shown by ``pytest -rs``, when it is not installed. Everything else in the
OCR test suite uses fakes and runs everywhere.

Lookup: ``II_TEST_TESSERACT_LIB`` and ``II_TEST_TESSDATA_DIR`` if set, else the
production paths under ``/opt/tesseract`` (present in the Docker test image).
"""

import os
from dataclasses import dataclass
from pathlib import Path

import pytest

from image_inspector.ocr.engine import MODEL_FILES


@dataclass(frozen=True)
class Engine:
    lib: Path
    tessdata: Path


def _find() -> Engine | None:
    lib = Path(os.environ.get("II_TEST_TESSERACT_LIB", "/opt/tesseract/lib/libtesseract.so.5"))
    tessdata = Path(os.environ.get("II_TEST_TESSDATA_DIR", "/opt/tesseract/tessdata"))
    if lib.is_file() and all((tessdata / name).is_file() for name in MODEL_FILES):
        return Engine(lib.resolve(), tessdata.resolve())
    return None


ENGINE = _find()

requires_ocr_engine = pytest.mark.skipif(
    ENGINE is None,
    reason="real OCR engine not installed (set II_TEST_TESSERACT_LIB and II_TEST_TESSDATA_DIR)",
)
