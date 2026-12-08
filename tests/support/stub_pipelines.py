"""Test pipelines for the worker. The job's input file holds a command, not an image.

Commands: ``ok``, ``slow:<seconds>``, ``block`` (ignores SIGTERM, then blocks in native
code), ``helper`` (starts an allow-listed ``sleeper`` helper, then blocks natively),
``crash``, ``hog:<megabytes>``, ``wrong`` (answers for another job), ``real`` (runs the
real stub pipeline on ``image.bin`` in the same job dir).

Marker files are written to ``$II_TEST_MARKER_DIR`` so that tests can find the PIDs of
processes that must be killed.
"""

import ctypes
import os
import signal
import time
from pathlib import Path

from image_inspector.pipeline import stub
from image_inspector.workers import helpers
from image_inspector.workers.protocol import ImageMetadata, Result, WorkerMessage

META = ImageMetadata("PNG", 1, 1, 1, 1, 0, False, 1, 0)


def _marker(name: str, value: str) -> None:
    directory = Path(os.environ["II_TEST_MARKER_DIR"])
    tmp = directory / (name + ".tmp")
    tmp.write_text(value)
    os.replace(tmp, directory / name)


def _native_block() -> None:
    ctypes.CDLL(None).sleep(1000)  # blocks in C; Python signal handlers cannot run


def dispatch(input_path: Path, job_id: str, limits: dict[str, int]) -> WorkerMessage:
    command = input_path.read_text().strip()
    verb, _, arg = command.partition(":")
    if verb == "ok":
        return Result(job_id, META)
    if verb == "slow":
        time.sleep(float(arg))
        return Result(job_id, META)
    if verb == "block":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        _marker("worker.pid", str(os.getpid()))
        _native_block()
    if verb == "helper":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        proc = helpers.start_helper_for_test("sleeper", ["1000"])
        _marker("helper.pid", str(proc.pid))
        _native_block()
    if verb == "crash":
        os._exit(13)
    if verb == "hog":
        data = bytearray(int(arg) * 1024 * 1024)
        for i in range(0, len(data), 4096):
            data[i] = 1
        _marker("hog.ready", "1")
        time.sleep(1000)
    if verb == "wrong":
        return Result("f" * 32, META)
    if verb == "real":
        return stub.run(input_path.parent / "image.bin", job_id, limits)
    raise RuntimeError("unknown test command")
