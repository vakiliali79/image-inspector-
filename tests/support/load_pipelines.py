"""Test pipelines with a ``load(options)`` hook (worker_main step 6).

``load`` writes the options it received to ``$II_TEST_MARKER_DIR``;
``run`` answers ``ok`` or, for the command ``huge``, a result too large for one
protocol message. ``failing``: ``load`` raises, so the worker never reports READY.
"""

import json
import os
from pathlib import Path

from image_inspector.ocr.result import OcrLine, OcrResult, OcrStats, OcrWord
from image_inspector.workers.protocol import ImageMetadata, Result, WorkerMessage

META = ImageMetadata("PNG", 1000, 1000, 1000, 1000, 0, False, 1, 0)


def load(options: dict[str, object]) -> None:
    directory = Path(os.environ["II_TEST_MARKER_DIR"])
    (directory / "load.json").write_text(json.dumps(options))


def run(input_path: Path, job_id: str, limits: dict[str, int]) -> WorkerMessage:
    if input_path.read_text().strip() == "huge":
        return Result(job_id, META, _huge())
    return Result(job_id, META)


def _huge() -> OcrResult:
    """Bypasses build_result's limits on purpose: far above MAX_MESSAGE_BYTES."""
    word = OcrWord("ب" * 1000, "ب" * 1000, 0.9, "confident", (0, 0, 10, 10))
    line = OcrLine(0, 0, "x", "x", (), 0.9, 0.9, "confident", "persian", "rtl",
                   (0, 0, 10, 10), (word,) * 150)  # fmt: skip
    stats = OcrStats(1, 150, 0.9, 0.9, 0, 0, 0)
    return OcrResult(1, "tesseract", "5.3.4", "fas", 1000, 1000, 0, "osd", 1.0, 0.0, "lines",
                     True, "rtl", False, (line,) * 3, (), (), stats, 1)  # fmt: skip
