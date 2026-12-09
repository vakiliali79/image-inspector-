"""A pipeline whose ``load`` fails: the worker must exit before READY."""

from pathlib import Path

from image_inspector.workers.protocol import WorkerMessage


def load(options: dict[str, object]) -> None:
    raise RuntimeError("model file missing")


def run(input_path: Path, job_id: str, limits: dict[str, int]) -> WorkerMessage:
    raise AssertionError("never called")
