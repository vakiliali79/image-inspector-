"""Tesseract CLI runner: `tesseract` processes per image (TSV word output).

Line text is the engine's words joined by one space, in the engine's reading order.
``--combine``: run ``fas+eng`` (primary) and ``fas`` (secondary); a primary word whose
confidence is below ``--swap-below`` is replaced by the secondary words covering the same
region if their mean confidence is at least ``--swap-margin`` higher.
``--scale``: resize the image before recognition (boxes are reported in original pixels).
"""

import argparse
import csv
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.ocr_bench.common import Line, run_all

parser = argparse.ArgumentParser()
parser.add_argument("set_dir", type=Path)
parser.add_argument("out", type=Path)
parser.add_argument("--tessdata", type=Path, required=True)
parser.add_argument("--lang", default="fas+eng")
parser.add_argument("--psm", default="3")
parser.add_argument("--scale", type=float, default=1.0)
parser.add_argument("--combine", action="store_true")
parser.add_argument("--swap-below", type=float, default=80.0)
parser.add_argument("--swap-margin", type=float, default=5.0)
parser.add_argument("--name", default="tesseract")
args = parser.parse_args()
env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
Word = dict[str, Any]


def tsv_words(image: Path, lang: str, tmp: Path) -> list[list[Word]]:
    base = tmp / lang.replace("+", "_")
    subprocess.run(
        [
            "tesseract",
            str(image),
            str(base),
            "--tessdata-dir",
            str(args.tessdata),
            "-l",
            lang,
            "--psm",
            args.psm,
            "tsv",
        ],
        check=True,
        env=env,
        capture_output=True,
    )
    lines: dict[tuple[str, str, str], list[Word]] = {}
    with base.with_suffix(".tsv").open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh, delimiter="\t", quoting=csv.QUOTE_NONE):
            if row["level"] == "5" and row["text"].strip():
                x, y, w, h = (int(row[k]) / args.scale for k in ("left", "top", "width", "height"))
                lines.setdefault((row["block_num"], row["par_num"], row["line_num"]), []).append(
                    {"text": row["text"], "conf": float(row["conf"]), "box": (x, y, x + w, y + h)}
                )
    return list(lines.values())


def overlap(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    area = (b[2] - b[0]) * (b[3] - b[1])
    return ix * iy / area if area > 0 else 0.0


def combine(primary: list[list[Word]], secondary: list[list[Word]]) -> list[list[Word]]:
    sec = [w for line in secondary for w in line]
    out = []
    for line in primary:
        new_line: list[Word] = []
        for word in line:
            if word["conf"] < args.swap_below:
                cover = [w for w in sec if overlap(word["box"], w["box"]) > 0.5]
                if cover:
                    mean = sum(w["conf"] for w in cover) / len(cover)
                    if mean >= word["conf"] + args.swap_margin:
                        new_line.extend(cover)
                        continue
            new_line.append(word)
        out.append(new_line)
    return out


def recognise(path: Path) -> list[Line]:
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        image = path
        if args.scale != 1.0:
            from PIL import Image

            with Image.open(path) as im:
                im = im.resize(
                    (round(im.width * args.scale), round(im.height * args.scale)),
                    Image.Resampling.LANCZOS,
                )
                image = tmp / "scaled.png"
                im.save(image)
        words = tsv_words(image, args.lang, tmp)
        if args.combine:
            words = combine(words, tsv_words(image, "fas", tmp))
    lines: list[Line] = []
    for line in words:
        x0 = min(w["box"][0] for w in line)
        y0 = min(w["box"][1] for w in line)
        x1 = max(w["box"][2] for w in line)
        y1 = max(w["box"][3] for w in line)
        lines.append(
            {
                "text": " ".join(w["text"] for w in line),
                "conf": sum(w["conf"] for w in line) / len(line) / 100,
                "box": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
            }
        )
    return lines


run_all(args.set_dir, args.out, args.name, recognise)
