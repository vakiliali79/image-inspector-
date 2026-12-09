"""Runner for the product OCR engine (image_inspector.ocr.engine), in-process C API.

Lines are reported as ``text_raw`` in the product's reading order.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from PIL import Image

from image_inspector.ocr.engine import OcrConfig, TesseractOcr
from tools.ocr_bench.common import Line, run_all

parser = argparse.ArgumentParser()
parser.add_argument("set_dir", type=Path)
parser.add_argument("out", type=Path)
parser.add_argument("--lib", type=Path, required=True)
parser.add_argument("--tessdata", type=Path, required=True)
parser.add_argument("--no-combine", action="store_true")
parser.add_argument("--no-orientation", action="store_true")
parser.add_argument("--target-line-height", type=int, default=48)
parser.add_argument("--fixed-scale", action="store_true", help="disable adaptive scaling")
parser.add_argument("--name", default="product")
parser.add_argument("--line-retry", type=float, nargs="*", default=None)
args = parser.parse_args()
config = OcrConfig(
    tesseract_lib=args.lib,
    tessdata_dir=args.tessdata,
    combine=not args.no_combine,
    orientation=not args.no_orientation,
    target_line_height=args.target_line_height,
    **({"min_scale": 1.0, "max_scale": 1.0} if args.fixed_scale else {}),
    **({"line_retry_factors": tuple(args.line_retry)} if args.line_retry is not None else {}),
)
engine = TesseractOcr(config)
orientation_log: list[tuple[str, int, str]] = []
not_recognised: dict[str, int] = {}


def recognise(path: Path) -> list[Line]:
    with Image.open(path) as im:
        result = engine.recognise(im.convert("RGB"))
    orientation_log.append((path.name, result.orientation_degrees, result.orientation_source))
    count = sum(1 for r in result.unreadable if r.reason == "not_recognised")
    if count:
        not_recognised[path.name] = count
    return [
        {
            "text": line.text_raw,
            "conf": line.confidence,
            "box": [
                [line.box[0], line.box[1]],
                [line.box[2], line.box[1]],
                [line.box[2], line.box[3]],
                [line.box[0], line.box[3]],
            ],
        }
        for line in result.lines
    ]


run_all(args.set_dir, args.out, args.name, recognise, warmup=args.set_dir / "clean_fa_00.png")
wrong = [entry for entry in orientation_log if entry[1] != 0]
print(f"orientation != 0 on {len(wrong)} upright images: {wrong}")
print(f"images with not_recognised regions: {len(not_recognised)} {sorted(not_recognised.items())}")
