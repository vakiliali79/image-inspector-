"""Shared helpers for the benchmark runners (stdlib only, so every engine venv can use it)."""

import json
import resource
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

Line = dict[str, Any]  # {"text": str, "conf": float, "box": [[x, y] * 4]}


def run_all(
    set_dir: Path,
    out: Path,
    engine: str,
    recognise: Callable[[Path], list[Line]],
    warmup: Path | None = None,
) -> None:
    manifest = json.loads((set_dir / "manifest.json").read_text(encoding="utf-8"))
    if warmup is not None:
        recognise(warmup)
    results = []
    for item in manifest["items"]:
        path = set_dir / item["file"]
        started = time.perf_counter()
        lines = recognise(path)
        ms = (time.perf_counter() - started) * 1000
        results.append({"file": item["file"], "ms": ms, "lines": lines})
    self_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    child_rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    out.write_text(
        json.dumps(
            {
                "engine": engine,
                "python": sys.version.split()[0],
                "peak_rss_kib_self": self_rss,
                "peak_rss_kib_children": child_rss,
                "results": results,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
