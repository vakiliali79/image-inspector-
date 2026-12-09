"""Test pipelines with a ``load(options)`` hook (worker_main step 6).

``load`` writes the options it received to ``$II_TEST_MARKER_DIR``;
``run`` answers ``ok`` or, for the command ``huge``, a result too large for one
protocol message (an oversized format string). ``failing``: ``load`` raises, so the
worker never reports READY.
"""

import json
import os
from pathlib import Path

from image_inspector.workers.protocol import ImageMetadata, Result, WorkerMessage

META = ImageMetadata("PNG", 1000, 1000, 1000, 1000, 0, False, 1, 0)


def load(options: dict[str, object]) -> None:
    directory = Path(os.environ["II_TEST_MARKER_DIR"])
    (directory / "load.json").write_text(json.dumps(options))


def run(input_path: Path, job_id: str, limits: dict[str, int]) -> WorkerMessage:
    if input_path.read_text().strip() == "huge":
        return Result(job_id, ImageMetadata("P" * 100_000, 1000, 1000, 1000, 1000, 0, False, 1, 0))
    return Result(job_id, META)
